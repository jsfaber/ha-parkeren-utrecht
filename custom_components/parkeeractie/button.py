"""Start and stop buttons for Parkeren Utrecht."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .base import ParkeeractieEntity
from .coordinator import ParkeeractieConfigEntry, ParkeeractieCoordinator

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ParkeeractieConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the buttons."""
    coordinator = entry.runtime_data
    async_add_entities([StartButton(coordinator), StopButton(coordinator)])


class StartButton(ParkeeractieEntity, ButtonEntity):
    """Park the selected favourite for the selected duration (spends balance)."""

    _attr_translation_key = "start_parking"

    def __init__(self, coordinator: ParkeeractieCoordinator) -> None:
        super().__init__(coordinator, "start_parking")

    async def async_press(self) -> None:
        await self.coordinator.async_start(
            self.coordinator.selected_plate or "", self.coordinator.duration_minutes
        )


class StopButton(ParkeeractieEntity, ButtonEntity):
    """Stop the sessions of the selected favourite."""

    _attr_translation_key = "stop_parking"

    def __init__(self, coordinator: ParkeeractieCoordinator) -> None:
        super().__init__(coordinator, "stop_parking")

    async def async_press(self) -> None:
        await self.coordinator.async_stop(self.coordinator.selected_plate or "")
