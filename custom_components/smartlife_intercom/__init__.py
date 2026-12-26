from __future__ import annotations

import logging
import re
from typing import Any

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import entity_registry as er

from .api import SmartLifeAuthError, SmartLifeError
from .bridge import CameraBridge, CameraBridgeError
from .coordinator import SmartLifeIntercomConfigEntry, SmartLifeIntercomCoordinator

LOGGER = logging.getLogger(__name__)

PLATFORMS = (
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CAMERA,
    Platform.EVENT,
    Platform.SENSOR,
)

# 1.1 keyed lock entities by ABLE's names: <dev>_148_open_door, <dev>_148_door_command
OLD_LOCK_UNIQUE_ID = re.compile(
    r"(?P<base>.+_\d+)_(?:open_[a-z0-9]+|(?P<command>[a-z0-9]+_command))"
)


async def async_migrate_entry(
    hass: HomeAssistant, entry: SmartLifeIntercomConfigEntry
) -> bool:
    if entry.version > 1:
        return False
    if entry.minor_version < 2:

        @callback
        def migrate(entity: er.RegistryEntry) -> dict[str, Any] | None:
            if not (match := OLD_LOCK_UNIQUE_ID.fullmatch(entity.unique_id)):
                return None
            suffix = "command" if match["command"] else "open"
            return {"new_unique_id": f"{match['base']}_{suffix}"}

        await er.async_migrate_entries(hass, entry.entry_id, migrate)
        hass.config_entries.async_update_entry(entry, minor_version=2)
    return True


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
    bridge.on_frozen_change = coordinator.async_update_listeners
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
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded and entry.runtime_data.bridge is not None:
        await entry.runtime_data.bridge.async_stop()
    return unloaded
