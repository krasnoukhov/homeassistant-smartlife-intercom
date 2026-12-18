from __future__ import annotations

from collections.abc import Awaitable

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import SmartLifeAuthError, SmartLifeError
from .const import DOMAIN, SD_FORMAT_CODE, SD_NO_CARD, SD_STATUS_CODE
from .coordinator import SmartLifeIntercomConfigEntry, SmartLifeIntercomCoordinator
from .entity import SmartLifeIntercomEntity, SmartLifeIntercomLockEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SmartLifeIntercomConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    entities: list[ButtonEntity] = [
        SmartLifeIntercomButton(coordinator, dp_id) for dp_id in coordinator.locks
    ]
    if {SD_FORMAT_CODE, SD_STATUS_CODE} <= coordinator.codes.keys():
        entities.append(SmartLifeIntercomFormatSdButton(coordinator))
    async_add_entities(entities)


async def _async_send(
    coordinator: SmartLifeIntercomCoordinator, command: Awaitable[None], failed: str
) -> None:
    try:
        await command
    except SmartLifeAuthError as err:
        coordinator.hass.config_entries.async_start_reauth(coordinator.config_entry)
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="auth_failed",
        ) from err
    except SmartLifeError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=failed,
            translation_placeholders={"error": str(err)},
        ) from err


class SmartLifeIntercomButton(SmartLifeIntercomLockEntity, ButtonEntity):
    def __init__(self, coordinator: SmartLifeIntercomCoordinator, dp_id: int) -> None:
        super().__init__(coordinator, dp_id, "open_")
        self._attr_unique_id = f"{coordinator.device_id}_{dp_id}_open"

    async def async_press(self) -> None:
        await _async_send(
            self.coordinator, self.coordinator.async_open(self.dp_id), "open_failed"
        )


class SmartLifeIntercomFormatSdButton(SmartLifeIntercomEntity, ButtonEntity):
    """Erases the monitor's SD card."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False
    _attr_translation_key = "format_sd_card"

    def __init__(self, coordinator: SmartLifeIntercomCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.device_id}_sd_format"

    @property
    def available(self) -> bool:
        status = self.coordinator.value(SD_STATUS_CODE)
        return super().available and status not in (None, SD_NO_CARD)

    async def async_press(self) -> None:
        await _async_send(
            self.coordinator, self.coordinator.async_format_sd(), "format_failed"
        )
