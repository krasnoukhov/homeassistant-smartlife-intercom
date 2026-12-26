from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
from functools import partial
import hashlib
import logging
import os
from pathlib import Path
import platform
import subprocess
import sys
import time

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_call_later

from .api import APP_KEY, SIGNING_KEY
from .const import (
    BRIDGE_DOWNLOAD_RETRY_SECONDS,
    BRIDGE_RELEASE,
    BRIDGE_SHA256,
    BRIDGE_URL,
    CAMERA_BRIDGE_PORT,
    CAMERA_CHANNEL_KEY,
    CAMERA_DEAD_SESSIONS,
    CAMERA_DEAD_WINDOW_SECONDS,
    CAMERA_GRACE_SECONDS,
    CAMERA_LIVE_PACKETS,
    CAMERA_PACKAGE,
    CAMERA_PHONE_DEVICE_ID,
    CAMERA_PORT,
    CAMERA_PROXY_HOST,
    CAMERA_PROXY_PORT,
    CAMERA_RESTART_BACKOFF_SECONDS,
    CAMERA_STALL_SECONDS,
    CAMERA_START_SECONDS,
    CONF_DEVICE_ID,
    CONF_DEVICE_NAME,
    CONF_ECODE,
    CONF_ENDPOINT,
    CONF_PARTNER_IDENTITY,
    CONF_SID,
)
from .rtsp import relay_from_bridge

LOGGER = logging.getLogger(__name__)

_ARCHES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}


def bridge_arch() -> str | None:
    """Release arch for this host, None where there is no bridge build."""
    if not sys.platform.startswith("linux"):
        return None
    return _ARCHES.get(platform.machine().lower())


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
        self._watchdog: asyncio.Task | None = None
        # Set while the bridge listens; proxy connections wait out a restart
        self._ready = asyncio.Event()
        self._viewers = 0  # proxy connections that sent PLAY
        self._media_due = 0.0  # monotonic time the next packet is due by
        self._last_media = float("-inf")
        self._last_restart = -CAMERA_RESTART_BACKOFF_SECONDS
        self._session_live = False
        self._dead_sessions = 0
        self.live_at = 0.0  # unix time video last really flowed
        self.frozen_at: float | None = None  # unix time the video froze
        self.on_frozen_change: Callable[[], None] | None = None
        self._arch = bridge_arch()
        self._retry: CALLBACK_TYPE | None = None

    @property
    def configured(self) -> bool:
        data = self.entry.data
        return bool(
            data.get(CONF_SID)
            and data.get(CONF_ECODE)
            and data.get(CONF_PARTNER_IDENTITY)
            and self._arch is not None
        )

    @property
    def binary(self) -> Path:
        return Path(__file__).with_name("bin") / (
            f"avent-webrtc-bridge-{BRIDGE_RELEASE}-linux-{self._arch}"
        )

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.returncode is None

    @property
    def stream_source(self) -> str:
        name = self.entry.data[CONF_DEVICE_NAME].replace(" ", "")
        return f"rtsp://127.0.0.1:{CAMERA_PORT}/{name}?rtsp_transport=tcp"

    async def async_start(self) -> bool:
        async with self._start_lock:
            if self.running:
                return True
            if not self.configured:
                return False
            if not await self._async_ensure_binary():
                return False
            self._last_media = float("-inf")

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
                if self._watchdog is None:
                    self._watchdog = self.hass.async_create_background_task(
                        self._async_watchdog(),
                        "smartlife_intercom camera stream watchdog",
                    )
                self._ready.set()
                return True
            await self.async_stop()
            return False

    async def _async_ensure_binary(self) -> bool:
        binary = self.binary
        if await self.hass.async_add_executor_job(binary.is_file):
            return True
        assert self._arch is not None
        url = BRIDGE_URL.format(release=BRIDGE_RELEASE, arch=self._arch)
        try:
            async with async_get_clientsession(self.hass).get(
                url, timeout=aiohttp.ClientTimeout(total=300)
            ) as response:
                response.raise_for_status()
                data = await response.read()
            await self.hass.async_add_executor_job(
                _install_binary, binary, data, BRIDGE_SHA256[self._arch]
            )
        except (aiohttp.ClientError, TimeoutError, OSError, CameraBridgeError) as err:
            LOGGER.warning(
                "Could not download the Smart Life intercom camera bridge from %s,"
                " retrying in %s s: %s",
                url,
                BRIDGE_DOWNLOAD_RETRY_SECONDS,
                err,
            )
            if self._retry is None:
                self._retry = async_call_later(
                    self.hass, BRIDGE_DOWNLOAD_RETRY_SECONDS, self._async_retry
                )
            return False
        LOGGER.info("Downloaded the Smart Life intercom camera bridge %s", url)
        return True

    async def _async_retry(self, _now: datetime) -> None:
        self._retry = None
        try:
            await self.async_start()
        except CameraBridgeError:
            LOGGER.exception("Could not start the Smart Life intercom camera bridge")

    async def async_stop(self) -> None:
        if self._retry is not None:
            self._retry()
            self._retry = None
        self._ready.clear()
        watchdog, self._watchdog = self._watchdog, None
        if watchdog is not None and watchdog is not asyncio.current_task():
            watchdog.cancel()
            await asyncio.gather(watchdog, return_exceptions=True)
        proxy_servers, self._proxy_servers = self._proxy_servers, []
        for proxy_server in proxy_servers:
            proxy_server.close()
        for proxy_server in proxy_servers:
            await proxy_server.wait_closed()
        for task in tuple(self._proxy_tasks):
            task.cancel()
        if self._proxy_tasks:
            await asyncio.gather(*self._proxy_tasks, return_exceptions=True)
        await self._async_stop_process()

    async def _async_stop_process(self) -> None:
        process = self._process
        self._process = None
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
                    await asyncio.start_server(self._async_proxy_connection, host, port)
                )
            except OSError as err:
                raise CameraBridgeError(
                    f"Could not start internal RTSP proxy on {host}:{port}: {err}"
                ) from err
            LOGGER.info("Smart Life intercom RTSP proxy listening on %s:%s", host, port)

    async def _async_watchdog(self) -> None:
        """Restarts the bridge when the stream goes silent under viewers.

        The monitor sometimes stops sending mid-session while the WebRTC
        connection stays up. The bridge doesn't notice and keeps serving the
        dead stream, also to viewers that reconnect; a new process starts a
        new session.
        """
        while True:
            await asyncio.sleep(1)
            # Checked after the first await: HA starts the task eagerly, before
            # async_start stores it
            if self._watchdog is not asyncio.current_task():
                return
            await self._async_check_media()

    async def _async_check_media(self) -> None:
        now = time.monotonic()
        if (
            not self._viewers
            or not self.running
            or now < self._media_due
            or now - self._last_restart < CAMERA_RESTART_BACKOFF_SECONDS
        ):
            return
        LOGGER.warning(
            "Smart Life intercom camera sent nothing for %.0f s with %s viewer(s); "
            "restarting its bridge",
            now - self._media_due + CAMERA_STALL_SECONDS,
            self._viewers,
        )
        self._count_dead_session(now)
        self._last_restart = now
        self._ready.clear()
        async with self._start_lock:
            await self._async_stop_process()
        self._media_due = time.monotonic() + CAMERA_START_SECONDS
        if not await self.async_start():
            LOGGER.warning(
                "Smart Life intercom camera bridge did not come back: %s",
                self._log_path,
            )

    def _count_dead_session(self, now: float) -> None:
        if self._session_live or now - self._last_restart > CAMERA_DEAD_WINDOW_SECONDS:
            self._dead_sessions = 0
        if not self._session_live:
            self._dead_sessions += 1
        self._session_live = False
        if self._dead_sessions >= CAMERA_DEAD_SESSIONS and self.frozen_at is None:
            LOGGER.warning("Smart Life intercom's video is frozen")
            self._set_frozen(time.time())

    def _set_frozen(self, at: float | None) -> None:
        if self.frozen_at == at:
            return
        self.frozen_at = at
        if self.on_frozen_change:
            self.on_frozen_change()

    def clear_frozen(self) -> None:
        self._dead_sessions = 0
        self._set_frozen(None)

    def _on_live(self) -> None:
        self._session_live = True
        self.live_at = time.time()
        self.clear_frozen()

    def _on_play(self) -> None:
        if not self._viewers:
            # Within its grace the bridge reuses the session, which may be the
            # dead one: HA's clients retry every ~5 s, so don't wait 10 s there
            now = time.monotonic()
            warm = now - self._last_media < CAMERA_GRACE_SECONDS
            if not warm:
                self._session_live = False
            self._media_due = now + (
                CAMERA_STALL_SECONDS if warm else CAMERA_START_SECONDS
            )
        self._viewers += 1

    def _on_media(self) -> None:
        self._last_media = time.monotonic()
        self._media_due = self._last_media + CAMERA_STALL_SECONDS

    async def _async_proxy_connection(
        self,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
    ) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._proxy_tasks.add(task)
        upstream_writer: asyncio.StreamWriter | None = None
        relays: list[asyncio.Future] = []
        playing = False
        packets = 0

        def on_media() -> None:
            nonlocal packets
            packets += 1
            self._on_media()
            if packets >= CAMERA_LIVE_PACKETS:
                self._on_live()

        def on_play() -> None:
            nonlocal playing
            if not playing:
                playing = True
                self._on_play()

        try:
            await asyncio.wait_for(self._ready.wait(), CAMERA_START_SECONDS)
            upstream_reader, upstream_writer = await asyncio.open_connection(
                "127.0.0.1", CAMERA_BRIDGE_PORT
            )
            relays = [
                asyncio.ensure_future(
                    _relay_to_bridge(client_reader, upstream_writer, on_play)
                ),
                asyncio.ensure_future(
                    relay_from_bridge(upstream_reader, client_writer, on_media)
                ),
            ]
            # Either side ending ends both, so a viewer whose bridge went away
            # reconnects at once
            done, _ = await asyncio.wait(relays, return_when=asyncio.FIRST_COMPLETED)
            for relay in done:
                relay.result()
        except asyncio.CancelledError:
            raise
        except (BrokenPipeError, ConnectionResetError):
            pass  # a viewer left
        except TimeoutError:
            LOGGER.warning("Smart Life intercom RTSP proxy: the bridge isn't running")
        except OSError as err:
            LOGGER.warning("Smart Life intercom RTSP proxy connection failed: %s", err)
        finally:
            if playing:
                self._viewers -= 1
            for relay in relays:
                relay.cancel()
            await asyncio.gather(*relays, return_exceptions=True)
            client_writer.close()
            if upstream_writer is not None:
                upstream_writer.close()
            close_tasks = [client_writer.wait_closed()]
            if upstream_writer is not None:
                close_tasks.append(upstream_writer.wait_closed())
            await asyncio.gather(*close_tasks, return_exceptions=True)
            if task is not None:
                self._proxy_tasks.discard(task)

    async def _async_monitor(self, process: asyncio.subprocess.Process) -> None:
        await process.wait()
        if self._process is process:
            self._process = None
        LOGGER.warning(
            "Smart Life intercom camera bridge stopped with code %s: %s",
            process.returncode,
            self._log_path,
        )


def _install_binary(path: Path, data: bytes, sha256: str) -> None:
    if hashlib.sha256(data).hexdigest() != sha256:
        raise CameraBridgeError("checksum mismatch")
    path.parent.mkdir(parents=True, exist_ok=True)
    partial_path = path.with_name(path.name + ".part")
    partial_path.write_bytes(data)
    partial_path.chmod(0o755)
    partial_path.replace(path)
    # Builds of other releases or arches
    for old in path.parent.glob("avent-webrtc-bridge-*"):
        if old != path:
            old.unlink()


def _prepare_work_dir(work_dir: Path) -> None:
    work_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(work_dir, 0o700)


async def _relay_to_bridge(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    on_play: Callable[[], None],
) -> None:
    while data := await reader.read(64 * 1024):
        if b"PLAY rtsp://" in data:
            on_play()
        writer.write(data)
        await writer.drain()
