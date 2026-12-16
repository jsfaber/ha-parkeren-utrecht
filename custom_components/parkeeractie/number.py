"""Duration number for Parkeren Utrecht."""

from __future__ import annotations

from homeassistant.components.number import NumberDeviceClass, NumberEntity
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .base import ParkeeractieEntity
from .const import MAX_DURATION_MINUTES
from .coordinator import ParkeeractieConfigEntry, ParkeeractieCoordinator

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ParkeeractieConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the number."""
    async_add_entities([DurationNumber(entry.runtime_data)])


class DurationNumber(ParkeeractieEntity, NumberEntity):
    """How long the start button parks."""

    _attr_translation_key = "duration"
    _attr_device_class = NumberDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_native_min_value = 15
    _attr_native_max_value = MAX_DURATION_MINUTES
    _attr_native_step = 15

    def __init__(self, coordinator: ParkeeractieCoordinator) -> None:
        super().__init__(coordinator, "duration")

    @property
    def native_value(self) -> int:
        return self.coordinator.duration_minutes

    async def async_set_native_value(self, value: float) -> None:
        self.coordinator.duration_minutes = int(value)
        self.async_write_ha_state()
