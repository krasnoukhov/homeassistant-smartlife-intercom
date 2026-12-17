from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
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
    CONF_COUNTRY_CODE,
    CONF_DEVICE_ID,
    CONF_ENDPOINT,
    CONF_SID,
    DOMAIN,
    LOCK_DPS,
    UPDATE_INTERVAL_SECONDS,
)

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
            logger=logging.getLogger(__name__),
            name=DOMAIN,
            update_interval=timedelta(seconds=UPDATE_INTERVAL_SECONDS),
            config_entry=config_entry,
        )
        self.config_entry = config_entry
        self.device_id = config_entry.data[CONF_DEVICE_ID]
        self.bridge: CameraBridge | None = None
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
        return device

    async def async_open(self, dp_id: int) -> None:
        await self.api.async_publish_dp(self.device_id, dp_id, True)

    async def async_ensure_bridge(self) -> bool:
        if self.bridge is None:
            return False
        return await self.bridge.async_start()
