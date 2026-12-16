"""Favourite select for Parkeren Utrecht."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import Favorite
from .base import ParkeeractieEntity
from .coordinator import ParkeeractieConfigEntry, ParkeeractieCoordinator

PARALLEL_UPDATES = 0


def label(fav: Favorite) -> str:
    """Option text of a favourite."""
    return f"{fav.name} ({fav.plate})" if fav.name else fav.plate


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ParkeeractieConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the select."""
    async_add_entities([FavoriteSelect(entry.runtime_data)])


class FavoriteSelect(ParkeeractieEntity, SelectEntity):
    """Which saved licence plate the start and stop buttons act on."""

    _attr_translation_key = "favorite"

    def __init__(self, coordinator: ParkeeractieCoordinator) -> None:
        super().__init__(coordinator, "favorite")

    @property
    def options(self) -> list[str]:
        return [label(fav) for fav in self.coordinator.data.favorites]

    @property
    def current_option(self) -> str | None:
        return next(
            (
                label(fav)
                for fav in self.coordinator.data.favorites
                if fav.plate == self.coordinator.selected_plate
            ),
            None,
        )

    async def async_select_option(self, option: str) -> None:
        self.coordinator.selected_plate = next(
            fav.plate for fav in self.coordinator.data.favorites if label(fav) == option
        )
        self.async_write_ha_state()
