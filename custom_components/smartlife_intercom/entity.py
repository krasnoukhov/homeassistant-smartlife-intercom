from __future__ import annotations

from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import SmartLifeIntercomCoordinator


class SmartLifeIntercomEntity(CoordinatorEntity[SmartLifeIntercomCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: SmartLifeIntercomCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_device_info = coordinator.device_info

    @property
    def available(self) -> bool:
        return super().available and bool(
            (self.coordinator.data or {}).get("isOnline")
        )


class SmartLifeIntercomLockEntity(SmartLifeIntercomEntity):
    """One entrance relay. Vendor names other than Door and Gate become "Lock N"."""

    def __init__(
        self, coordinator: SmartLifeIntercomCoordinator, dp_id: int, prefix: str
    ) -> None:
        super().__init__(coordinator)
        self.dp_id = dp_id
        name = coordinator.locks[dp_id].lower()
        if name in ("door", "gate"):
            self._attr_translation_key = f"{prefix}{name}"
        else:
            self._attr_translation_key = f"{prefix}lock"
            self._attr_translation_placeholders = {
                "number": str(list(coordinator.locks).index(dp_id) + 1)
            }
