from __future__ import annotations

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import EVENT_EXTERNAL, EVENT_NOT_RECEIVED, EVENT_RECEIVED
from .coordinator import SmartLifeIntercomConfigEntry, SmartLifeIntercomCoordinator
from .entity import SmartLifeIntercomLockEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SmartLifeIntercomConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        SmartLifeIntercomLockEvent(coordinator, dp_id) for dp_id in coordinator.locks
    )


class SmartLifeIntercomLockEvent(SmartLifeIntercomLockEntity, EventEntity):
    """What became of a lock command: the monitor got it (`received`), didn't
    (`not_received`), or one came from its screen or the app (`external`).
    Getting it is not opening: the door opens only during a call."""

    def __init__(self, coordinator: SmartLifeIntercomCoordinator, dp_id: int) -> None:
        super().__init__(coordinator, dp_id, "")
        self._attr_event_types = [EVENT_RECEIVED, EVENT_NOT_RECEIVED, EVENT_EXTERNAL]
        self._attr_unique_id = f"{coordinator.device_id}_{dp_id}_command"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_add_lock_listener(self._async_handle_lock)
        )

    @callback
    def _async_handle_lock(
        self, dp_id: int, event_type: str, pressed: float | None, at: int | None
    ) -> None:
        if dp_id != self.dp_id:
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
