from __future__ import annotations

import asyncio
import logging
import os
import subprocess
from functools import partial
from pathlib import Path

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .api import APP_KEY
from .const import (
    CAMERA_BRIDGE_PORT,
    CAMERA_CHANNEL_KEY,
    CAMERA_PACKAGE,
    CAMERA_PHONE_DEVICE_ID,
    CAMERA_PORT,
    CAMERA_PROXY_HOST,
    CAMERA_PROXY_PORT,
    CONF_DEVICE_ID,
    CONF_DEVICE_NAME,
    CONF_ECODE,
    CONF_ENDPOINT,
    CONF_PARTNER_IDENTITY,
    CONF_SID,
)
from .rtsp import relay_from_bridge

LOGGER = logging.getLogger(__name__)

SIGNING_KEY = (
    "0F:C3:61:99:9C:C0:C3:5B:A8:AC:A5:7D:AA:55:93:A2:"
    "0C:F5:57:27:70:2E:A8:5A:D7:B3:22:89:49:F8:88:FE_"
    "jfg5rs5kkmrj5mxahugvucrsvw43t48x_"
    "r3me7ghmxjevrvnpemwmhw3fxtacphyg"
)


class CameraBridgeError(Exception):
    pass


class CameraBridge:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self._process: asyncio.subprocess.Process | None = None
        self._monitor: asyncio.Task | None = None
        self._proxy_servers: list[asyncio.AbstractServer] = []
        self._proxy_tasks: set[asyncio.Task] = set()
        self._start_lock = asyncio.Lock()
        self._log_path: Path | None = None

    @property
    def configured(self) -> bool:
        data = self.entry.data
        return bool(
            data.get(CONF_SID)
            and data.get(CONF_ECODE)
            and data.get(CONF_PARTNER_IDENTITY)
            and self.binary.is_file()
        )

    @property
    def binary(self) -> Path:
        return Path(__file__).with_name("bin") / "avent-webrtc-bridge-linux-amd64"

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.returncode is None

    @property
    def stream_source(self) -> str:
        name = self.entry.data[CONF_DEVICE_NAME].replace(" ", "")
        return (
            f"rtsp://127.0.0.1:{CAMERA_PORT}/{name}"
            "?rtsp_transport=tcp"
        )

    async def async_start(self) -> bool:
        async with self._start_lock:
            if self.running:
                return True
            if not self.configured:
                return False

            work_dir = Path(
                self.hass.config.path(
                    ".storage", "smartlife_intercom_camera", self.entry.entry_id
                )
            )
            await self.hass.async_add_executor_job(_prepare_work_dir, work_dir)
            self._log_path = work_dir / "bridge.log"
            log_file = await self.hass.async_add_executor_job(
                partial(self._log_path.open, "ab")
            )

            data = self.entry.data
            args = [
                str(self.binary),
                "direct",
                "--signing-key",
                SIGNING_KEY,
                "--sid",
                data[CONF_SID],
                "--ecode",
                data[CONF_ECODE],
                "--partner",
                data[CONF_PARTNER_IDENTITY],
                "--app-key",
                APP_KEY,
                "--device-id",
                CAMERA_PHONE_DEVICE_ID,
                "--ch-key",
                CAMERA_CHANNEL_KEY,
                "--api-host",
                data[CONF_ENDPOINT],
                "--package",
                CAMERA_PACKAGE,
                "--camera-id",
                data[CONF_DEVICE_ID],
                "--camera-name",
                data[CONF_DEVICE_NAME],
                "--port",
                str(CAMERA_BRIDGE_PORT),
            ]
            try:
                self._process = await asyncio.create_subprocess_exec(
                    *args,
                    cwd=work_dir,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                    limit=1024 * 1024,
                )
            except OSError as err:
                log_file.close()
                raise CameraBridgeError(str(err)) from err
            log_file.close()
            process = self._process

            for _ in range(100):
                if process.returncode is not None:
                    await process.wait()
                    self._process = None
                    LOGGER.warning(
                        "Smart Life intercom camera bridge exited with code %s: %s",
                        process.returncode,
                        self._log_path,
                    )
                    return False
                try:
                    _reader, writer = await asyncio.wait_for(
                        asyncio.open_connection("127.0.0.1", CAMERA_BRIDGE_PORT),
                        timeout=0.2,
                    )
                except (OSError, TimeoutError):
                    await asyncio.sleep(0.1)
                    continue
                writer.close()
                await writer.wait_closed()
                self._monitor = self.hass.async_create_background_task(
                    self._async_monitor(process),
                    "smartlife_intercom camera bridge monitor",
                )
                try:
                    await self._async_start_proxy()
                except CameraBridgeError:
                    await self.async_stop()
                    raise
                return True
            await self.async_stop()
            return False

    async def async_stop(self) -> None:
        process = self._process
        self._process = None
        proxy_servers, self._proxy_servers = self._proxy_servers, []
        for proxy_server in proxy_servers:
            proxy_server.close()
        for proxy_server in proxy_servers:
            await proxy_server.wait_closed()
        for task in tuple(self._proxy_tasks):
            task.cancel()
        if self._proxy_tasks:
            await asyncio.gather(*self._proxy_tasks, return_exceptions=True)
        if self._monitor is not None:
            monitor = self._monitor
            self._monitor = None
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)
        if process is None or process.returncode is not None:
            return
        process.terminate()
        try:
            await asyncio.wait_for(process.wait(), timeout=5)
        except TimeoutError:
            process.kill()
            await process.wait()

    async def _async_start_proxy(self) -> None:
        """Serves the bridge's RTSP to HA (loopback) and to add-ons (Supervisor)."""
        if self._proxy_servers:
            return
        for host, port in (
            ("127.0.0.1", CAMERA_PORT),
            (CAMERA_PROXY_HOST, CAMERA_PROXY_PORT),
        ):
            try:
                self._proxy_servers.append(
                    await asyncio.start_server(
                        self._async_proxy_connection, host, port
                    )
                )
            except OSError as err:
                raise CameraBridgeError(
                    f"Could not start internal RTSP proxy on {host}:{port}: {err}"
                ) from err
            LOGGER.info(
                "Smart Life intercom RTSP proxy listening on %s:%s", host, port
            )

    async def _async_proxy_connection(
        self,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
    ) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._proxy_tasks.add(task)
        upstream_writer: asyncio.StreamWriter | None = None
        try:
            upstream_reader, upstream_writer = await asyncio.open_connection(
                "127.0.0.1", CAMERA_BRIDGE_PORT
            )
            await asyncio.gather(
                _relay_stream(client_reader, upstream_writer),
                relay_from_bridge(upstream_reader, client_writer),
            )
        except asyncio.CancelledError:
            raise
        except (BrokenPipeError, ConnectionResetError):
            pass  # a viewer left
        except OSError as err:
            LOGGER.warning("Smart Life intercom RTSP proxy connection failed: %s", err)
        finally:
            client_writer.close()
            if upstream_writer is not None:
                upstream_writer.close()
            close_tasks = [client_writer.wait_closed()]
            if upstream_writer is not None:
                close_tasks.append(upstream_writer.wait_closed())
            await asyncio.gather(*close_tasks, return_exceptions=True)
            if task is not None:
                self._proxy_tasks.discard(task)

    async def _async_monitor(
        self, process: asyncio.subprocess.Process
    ) -> None:
        await process.wait()
        if self._process is process:
            self._process = None
        LOGGER.warning(
            "Smart Life intercom camera bridge stopped with code %s: %s",
            process.returncode,
            self._log_path,
        )


def _prepare_work_dir(work_dir: Path) -> None:
    work_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(work_dir, 0o700)


async def _relay_stream(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    while data := await reader.read(64 * 1024):
        writer.write(data)
        await writer.drain()
