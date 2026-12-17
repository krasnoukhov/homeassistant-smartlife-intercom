from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import SmartLifeAuthError, SmartLifeError
from .const import (
    CONF_DEVICE_NAME,
    DOMAIN,
    LOCK_DOOR,
    LOCK_GATE,
    MANUFACTURER,
    MODEL,
)
from .coordinator import SmartLifeIntercomConfigEntry, SmartLifeIntercomCoordinator

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class SmartLifeIntercomButtonDescription(ButtonEntityDescription):
    dp_id: int


BUTTONS = (
    SmartLifeIntercomButtonDescription(
        key="open_door",
        name="Open door",
        icon="mdi:door-open",
        dp_id=LOCK_DOOR,
    ),
    SmartLifeIntercomButtonDescription(
        key="open_gate",
        name="Open gate",
        icon="mdi:gate-open",
        dp_id=LOCK_GATE,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SmartLifeIntercomConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        SmartLifeIntercomButton(coordinator, description)
        for description in BUTTONS
    )


class SmartLifeIntercomButton(
    CoordinatorEntity[SmartLifeIntercomCoordinator], ButtonEntity
):
    entity_description: SmartLifeIntercomButtonDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: SmartLifeIntercomCoordinator,
        description: SmartLifeIntercomButtonDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = (
            f"{coordinator.device_id}_{description.dp_id}_{description.key}"
        )

        device = coordinator.data
        self._attr_device_info = {
            "identifiers": {("tuya", coordinator.device_id)},
            "manufacturer": MANUFACTURER,
            "model": MODEL,
            "name": coordinator.config_entry.data[CONF_DEVICE_NAME],
            "sw_version": device.get("verSw"),
        }

    @property
    def available(self) -> bool:
        return super().available and bool(
            (self.coordinator.data or {}).get("isOnline")
        )

    async def async_press(self) -> None:
        try:
            await self.coordinator.async_open(self.entity_description.dp_id)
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
