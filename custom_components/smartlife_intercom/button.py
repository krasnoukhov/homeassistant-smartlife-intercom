from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import SmartLifeAuthError, SmartLifeError
from .const import DOMAIN
from .coordinator import SmartLifeIntercomConfigEntry, SmartLifeIntercomCoordinator
from .entity import SmartLifeIntercomLockEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SmartLifeIntercomConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        SmartLifeIntercomButton(coordinator, dp_id) for dp_id in coordinator.locks
    )


class SmartLifeIntercomButton(SmartLifeIntercomLockEntity, ButtonEntity):
    def __init__(self, coordinator: SmartLifeIntercomCoordinator, dp_id: int) -> None:
        super().__init__(coordinator, dp_id, "open_")
        self._attr_unique_id = f"{coordinator.device_id}_{dp_id}_open"

    async def async_press(self) -> None:
        try:
            await self.coordinator.async_open(self.dp_id)
        except SmartLifeAuthError as err:
            self.hass.config_entries.async_start_reauth(
                self.coordinator.config_entry
            )
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="auth_failed",
            ) from err
        except SmartLifeError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="open_failed",
                translation_placeholders={"error": str(err)},
            ) from err
