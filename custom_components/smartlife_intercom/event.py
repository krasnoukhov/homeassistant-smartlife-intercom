from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.event import EventEntity, EventEntityDescription
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import (
    CONF_DEVICE_NAME,
    EVENT_EXTERNAL,
    EVENT_NOT_RECEIVED,
    EVENT_RECEIVED,
    LOCK_DOOR,
    LOCK_GATE,
    MANUFACTURER,
    MODEL,
)
from .coordinator import SmartLifeIntercomConfigEntry, SmartLifeIntercomCoordinator

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class SmartLifeIntercomLockEventDescription(EventEntityDescription):
    dp_id: int


EVENTS = (
    SmartLifeIntercomLockEventDescription(
        key="door", translation_key="door", icon="mdi:door", dp_id=LOCK_DOOR
    ),
    SmartLifeIntercomLockEventDescription(
        key="gate", translation_key="gate", icon="mdi:gate", dp_id=LOCK_GATE
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SmartLifeIntercomConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        SmartLifeIntercomLockEvent(coordinator, description) for description in EVENTS
    )


class SmartLifeIntercomLockEvent(
    CoordinatorEntity[SmartLifeIntercomCoordinator], EventEntity
):
    """What became of a lock command: the monitor got it (`received`), didn't
    (`not_received`), or one came from its screen or the app (`external`).
    Getting it is not opening: the door opens only during a call."""

    entity_description: SmartLifeIntercomLockEventDescription
    _attr_has_entity_name = True
    _attr_event_types = [EVENT_RECEIVED, EVENT_NOT_RECEIVED, EVENT_EXTERNAL]

    def __init__(
        self,
        coordinator: SmartLifeIntercomCoordinator,
        description: SmartLifeIntercomLockEventDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = (
            f"{coordinator.device_id}_{description.dp_id}_{description.key}_command"
        )
        self._attr_device_info = {
            "identifiers": {("tuya", coordinator.device_id)},
            "manufacturer": MANUFACTURER,
            "model": MODEL,
            "name": coordinator.config_entry.data[CONF_DEVICE_NAME],
            "sw_version": (coordinator.data or {}).get("verSw"),
        }

    @property
    def available(self) -> bool:
        return super().available and bool(
            (self.coordinator.data or {}).get("isOnline")
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_add_lock_listener(self._async_handle_lock)
        )

    @callback
    def _async_handle_lock(
        self, dp_id: int, event_type: str, pressed: float | None, at: int | None
    ) -> None:
        if dp_id != self.entity_description.dp_id:
            return
        self._trigger_event(
            event_type,
            {
                "pressed_at": _iso(pressed),
                "reported_at": _iso(at),
            },
        )
        self.async_write_ha_state()


def _iso(timestamp: float | None) -> str | None:
    if timestamp is None:
        return None
    return dt_util.utc_from_timestamp(timestamp).isoformat()
