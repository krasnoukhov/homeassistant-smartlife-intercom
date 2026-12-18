from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory, UnitOfInformation
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import SD_NO_CARD, SD_STATUS_CODE, SD_STATUSES, SD_STORAGE_CODE
from .coordinator import SmartLifeIntercomConfigEntry, SmartLifeIntercomCoordinator
from .entity import SmartLifeIntercomEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SmartLifeIntercomConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = []
    if SD_STATUS_CODE in coordinator.codes:
        entities.append(SmartLifeIntercomSdStatus(coordinator))
    if SD_STORAGE_CODE in coordinator.codes:
        entities += [
            SmartLifeIntercomSdStorage(coordinator, "sd_capacity", 0),
            SmartLifeIntercomSdStorage(coordinator, "sd_free", 2),
        ]
    async_add_entities(entities)


class SmartLifeIntercomSdStatus(SmartLifeIntercomEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "sd_card"

    def __init__(self, coordinator: SmartLifeIntercomCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_options = list(SD_STATUSES.values())
        self._attr_unique_id = f"{coordinator.device_id}_sd_status"

    @property
    def native_value(self) -> str | None:
        return SD_STATUSES.get(_int(self.coordinator.value(SD_STATUS_CODE)))


class SmartLifeIntercomSdStorage(SmartLifeIntercomEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.DATA_SIZE
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_native_unit_of_measurement = UnitOfInformation.KIBIBYTES
    _attr_suggested_unit_of_measurement = UnitOfInformation.GIBIBYTES
    _attr_suggested_display_precision = 1

    def __init__(
        self, coordinator: SmartLifeIntercomCoordinator, key: str, index: int
    ) -> None:
        super().__init__(coordinator)
        self._attr_translation_key = key
        self._attr_unique_id = f"{coordinator.device_id}_{key}"
        self._index = index

    @property
    def native_value(self) -> int | None:
        if _int(self.coordinator.value(SD_STATUS_CODE)) == SD_NO_CARD:
            return None
        parts = str(self.coordinator.value(SD_STORAGE_CODE) or "").split("|")
        return _int(parts[self._index]) if len(parts) == 3 else None


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
