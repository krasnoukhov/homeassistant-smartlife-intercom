from __future__ import annotations

import logging

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady

from .api import SmartLifeAuthError, SmartLifeError
from .bridge import CameraBridge, CameraBridgeError
from .coordinator import SmartLifeIntercomConfigEntry, SmartLifeIntercomCoordinator

LOGGER = logging.getLogger(__name__)

PLATFORMS = (Platform.BUTTON, Platform.CAMERA, Platform.EVENT)


async def async_setup_entry(
    hass: HomeAssistant, entry: SmartLifeIntercomConfigEntry
) -> bool:
    coordinator = SmartLifeIntercomCoordinator(hass, entry)
    try:
        await coordinator.async_config_entry_first_refresh()
    except ConfigEntryAuthFailed:
        raise
    except (SmartLifeAuthError, SmartLifeError) as err:
        raise ConfigEntryNotReady from err
    bridge = CameraBridge(hass, entry)
    coordinator.bridge = bridge
    if bridge.configured:
        try:
            await bridge.async_start()
        except CameraBridgeError:
            LOGGER.exception("Could not start the Smart Life intercom camera bridge")
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: SmartLifeIntercomConfigEntry
) -> bool:
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        if entry.runtime_data.bridge is not None:
            await entry.runtime_data.bridge.async_stop()
    return unloaded
