from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    SmartLifeApi,
    SmartLifeAuthError,
    SmartLifeError,
    _schema_ids,
)
from .const import (
    ACK_POLL_SECONDS,
    ACK_SKEW_SECONDS,
    ACK_TIMEOUT_SECONDS,
    CONF_COUNTRY_CODE,
    CONF_DEVICE_ID,
    CONF_ENDPOINT,
    CONF_SID,
    DOMAIN,
    EVENT_EXTERNAL,
    EVENT_NOT_RECEIVED,
    EVENT_RECEIVED,
    LOCK_DPS,
    UPDATE_INTERVAL_SECONDS,
)

LOGGER = logging.getLogger(__name__)

# (dp, event type, unix time of the press or None, unix time of the report or None)
LockListener = Callable[[int, str, float | None, int | None], None]

SmartLifeIntercomConfigEntry = ConfigEntry
if TYPE_CHECKING:
    from .bridge import CameraBridge


class SmartLifeIntercomCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    config_entry: SmartLifeIntercomConfigEntry

    def __init__(
        self, hass: HomeAssistant, config_entry: SmartLifeIntercomConfigEntry
    ) -> None:
        super().__init__(
            hass,
            logger=LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=UPDATE_INTERVAL_SECONDS),
            config_entry=config_entry,
        )
        self.config_entry = config_entry
        self.device_id = config_entry.data[CONF_DEVICE_ID]
        self.bridge: CameraBridge | None = None
        # Log reports up to this time per DP are handled; older ones never fire
        self._handled = dict.fromkeys(LOCK_DPS, int(time.time()))
        self._pending: dict[int, list[float]] = {dp: [] for dp in LOCK_DPS}
        self._ack_lock = asyncio.Lock()
        self._lock_listeners: list[LockListener] = []
        self.api = SmartLifeApi(
            async_get_clientsession(hass),
            config_entry.data["email"],
            config_entry.data[CONF_COUNTRY_CODE],
            sid=config_entry.data[CONF_SID],
            endpoint=config_entry.data[CONF_ENDPOINT],
        )

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            device = await self.api.async_get_device(self.device_id)
        except SmartLifeAuthError as err:
            raise ConfigEntryAuthFailed from err
        except SmartLifeError as err:
            raise UpdateFailed(str(err)) from err
        schema_ids = _schema_ids(device.get("schema"))
        if LOCK_DPS - schema_ids:
            raise UpdateFailed("Intercom lock controls are missing from Smart Life")
        # Catches opens from the monitor's screen or the Smart Life app
        await self._async_check_acks()
        return device

    async def async_open(self, dp_id: int) -> None:
        pressed = time.time()
        await self.api.async_publish_dp(self.device_id, dp_id, True)
        self._pending[dp_id].append(pressed)
        self.config_entry.async_create_background_task(
            self.hass,
            self._async_wait_ack(dp_id, pressed),
            f"{DOMAIN} ack {dp_id}",
        )

    @callback
    def async_add_lock_listener(self, listener: LockListener) -> CALLBACK_TYPE:
        self._lock_listeners.append(listener)
        return lambda: self._lock_listeners.remove(listener)

    async def _async_wait_ack(self, dp_id: int, pressed: float) -> None:
        deadline = pressed + ACK_TIMEOUT_SECONDS
        while time.time() < deadline:
            await asyncio.sleep(ACK_POLL_SECONDS)
            await self._async_check_acks()
            if pressed not in self._pending[dp_id]:
                return
        if pressed in self._pending[dp_id]:
            self._pending[dp_id].remove(pressed)
            self._notify(dp_id, EVENT_NOT_RECEIVED, pressed, None)

    async def _async_check_acks(self) -> None:
        async with self._ack_lock:
            try:
                reports = await self.api.async_get_dp_log(self.device_id, LOCK_DPS)
            except SmartLifeError as err:
                LOGGER.debug("Could not read the intercom's DP log: %s", err)
                return
            for dp_id, at in sorted(reports, key=lambda report: report[1]):
                if dp_id not in self._handled or at <= self._handled[dp_id]:
                    continue
                self._handled[dp_id] = at
                pending = self._pending[dp_id]
                if pending and at >= pending[0] - ACK_SKEW_SECONDS:
                    self._notify(dp_id, EVENT_RECEIVED, pending.pop(0), at)
                else:
                    self._notify(dp_id, EVENT_EXTERNAL, None, at)

    def _notify(
        self, dp_id: int, event_type: str, pressed: float | None, at: int | None
    ) -> None:
        for listener in list(self._lock_listeners):
            listener(dp_id, event_type, pressed, at)

    async def async_ensure_bridge(self) -> bool:
        if self.bridge is None:
            return False
        return await self.bridge.async_start()
