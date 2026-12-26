from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import SmartLifeIntercomConfigEntry, SmartLifeIntercomCoordinator
from .entity import SmartLifeIntercomEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SmartLifeIntercomConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    bridge = coordinator.bridge
    if coordinator.reports_rings or (bridge is not None and bridge.configured):
        async_add_entities([SmartLifeIntercomFrozen(coordinator)])


class SmartLifeIntercomFrozen(SmartLifeIntercomEntity, BinarySensorEntity):
    """On while the monitor is online but its video hangs, so rings don't arrive."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "frozen"

    def __init__(self, coordinator: SmartLifeIntercomCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.device_id}_frozen"

    @property
    def is_on(self) -> bool:
        return self.coordinator.frozen is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        reason, since = self.coordinator.frozen or (None, None)
        return {
            "reason": reason,
            "since": since and dt_util.utc_from_timestamp(since).isoformat(),
        }
