from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Callable
from datetime import timedelta
import logging
import time
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    SmartLifeApi,
    SmartLifeAuthError,
    SmartLifeError,
    dp_ids,
    lock_dps,
)
from .const import (
    ACK_POLL_SECONDS,
    ACK_SKEW_SECONDS,
    ACK_TIMEOUT_SECONDS,
    CONF_COUNTRY_CODE,
    CONF_DEVICE_ID,
    CONF_DEVICE_NAME,
    CONF_ENDPOINT,
    CONF_SID,
    DOMAIN,
    DP_LOG_LIMIT,
    EVENT_EXTERNAL,
    EVENT_NOT_RECEIVED,
    EVENT_RECEIVED,
    FROZEN_RING,
    FROZEN_VIDEO,
    KNOWN_PRODUCTS,
    MANUFACTURER,
    SD_FORMAT_CODE,
    SD_STATUS_CODE,
    UPDATE_INTERVAL_SECONDS,
)
from .frozen import RING_CODES, lost_ring_at, working_at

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
        # Lock DP -> name, from the schema
        self.locks: dict[int, str] = {}
        # DP code -> id, from the schema
        self.codes: dict[str, int] = {}
        # Log reports up to this time per DP are handled; older ones never fire
        self._since = int(time.time())
        self._handled: dict[int, int] = {}
        self._pending: defaultdict[int, list[float]] = defaultdict(list)
        self._ack_lock = asyncio.Lock()
        self._lock_listeners: list[LockListener] = []
        self._lost_ring_at: int | None = None
        self._working_at = 0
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
        if not (locks := lock_dps(device.get("schema"))):
            raise UpdateFailed("Intercom lock controls are missing from Smart Life")
        self.locks = locks
        self.codes = dp_ids(device.get("schema"))
        # Catches opens from the monitor's screen or the Smart Life app, and
        # rings a frozen monitor didn't finish
        await self._async_check_log()
        if self.bridge is not None and not device.get("isOnline"):
            self.bridge.clear_frozen()  # no video because it's offline
        return device

    def value(self, code: str) -> Any:
        """The DP's last reported value, None if the device has no such DP."""
        if (dp_id := self.codes.get(code)) is None:
            return None
        return ((self.data or {}).get("dps") or {}).get(str(dp_id))

    @property
    def reports_rings(self) -> bool:
        return all(code in self.codes for code in RING_CODES)

    @property
    def frozen(self) -> tuple[str, float] | None:
        """What gave the freeze away and when, None while the monitor works."""
        live_at = self.bridge.live_at if self.bridge else 0
        if self._lost_ring_at is not None and self._lost_ring_at > live_at:
            return FROZEN_RING, self._lost_ring_at
        frozen_at = self.bridge.frozen_at if self.bridge else None
        if frozen_at is not None and frozen_at > self._working_at:
            return FROZEN_VIDEO, frozen_at
        return None

    async def async_format_sd(self) -> None:
        await self.api.async_publish_dp(
            self.device_id, self.codes[SD_FORMAT_CODE], True
        )
        await self.async_request_refresh()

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
            await self._async_check_log()
            if pressed not in self._pending[dp_id]:
                return
        if pressed in self._pending[dp_id]:
            self._pending[dp_id].remove(pressed)
            self._notify(dp_id, EVENT_NOT_RECEIVED, pressed, None)

    async def _async_check_log(self) -> None:
        watched: dict[int, str] = {}
        if self.reports_rings:
            watched = {
                self.codes[code]: code
                for code in (*RING_CODES, SD_STATUS_CODE)
                if code in self.codes
            }
        async with self._ack_lock:
            try:
                reports = await self.api.async_get_dp_log(
                    self.device_id, {*self.locks, *watched}, DP_LOG_LIMIT
                )
            except SmartLifeError as err:
                LOGGER.debug("Could not read the intercom's DP log: %s", err)
                return
            times: defaultdict[str, list[int]] = defaultdict(list)
            for dp_id, at in reports:
                if dp_id in watched:
                    times[watched[dp_id]].append(at)
            self._lost_ring_at = lost_ring_at(times, time.time())
            self._working_at = working_at(times)
            for dp_id, at in sorted(reports, key=lambda report: report[1]):
                if dp_id not in self.locks or at <= self._handled.get(
                    dp_id, self._since
                ):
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

    @property
    def device_info(self) -> DeviceInfo:
        product_id = (self.data or {}).get("productId")
        manufacturer, model = KNOWN_PRODUCTS.get(product_id, (MANUFACTURER, None))
        return DeviceInfo(
            identifiers={("tuya", self.device_id)},
            manufacturer=manufacturer,
            model=model,
            model_id=product_id,
            name=self.config_entry.data[CONF_DEVICE_NAME],
            sw_version=(self.data or {}).get("verSw"),
        )

    async def async_ensure_bridge(self) -> bool:
        if self.bridge is None:
            return False
        return await self.bridge.async_start()
