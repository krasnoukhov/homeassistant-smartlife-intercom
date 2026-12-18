from __future__ import annotations

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SmartLifeIntercomConfigEntry, SmartLifeIntercomCoordinator
from .entity import SmartLifeIntercomEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SmartLifeIntercomConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    if coordinator.bridge is None or not coordinator.bridge.configured:
        return
    async_add_entities([SmartLifeIntercomCamera(coordinator)])


class SmartLifeIntercomCamera(SmartLifeIntercomEntity, Camera):
    _attr_name = "Live"
    _attr_supported_features = CameraEntityFeature.STREAM

    def __init__(self, coordinator: SmartLifeIntercomCoordinator) -> None:
        SmartLifeIntercomEntity.__init__(self, coordinator)
        Camera.__init__(self)
        self._attr_unique_id = f"{coordinator.device_id}_live"

    @property
    def available(self) -> bool:
        bridge = self.coordinator.bridge
        return super().available and bridge is not None and bridge.running

    async def stream_source(self) -> str | None:
        if not await self.coordinator.async_ensure_bridge():
            return None
        assert self.coordinator.bridge is not None
        return self.coordinator.bridge.stream_source

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        return None
