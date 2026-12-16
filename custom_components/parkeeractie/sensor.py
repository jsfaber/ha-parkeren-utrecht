"""Sensors for Parkeren Utrecht."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import Overview
from .base import ParkeeractieEntity
from .coordinator import ParkeeractieConfigEntry, ParkeeractieCoordinator

PARALLEL_UPDATES = 0


def time_balance(data: Overview) -> int | None:
    """Minutes left on the first permit that has a time balance."""
    return next(
        (
            p.time_balance_minutes
            for p in data.permits
            if p.time_balance_minutes is not None
        ),
        None,
    )


def minutes_to_raw(minutes: int | None) -> str | None:
    """Format minutes as HH:MM:00, like the old sensor did."""
    return None if minutes is None else f"{minutes // 60:02d}:{minutes % 60:02d}:00"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ParkeeractieConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors."""
    coordinator = entry.runtime_data
    async_add_entities(
        [
            SaldoSensor(coordinator),
            TimeRemainingSensor(coordinator),
            ActiveSessionsSensor(coordinator),
        ]
    )


class SaldoSensor(ParkeeractieEntity, SensorEntity):
    """Balance of the parking account."""

    _attr_translation_key = "saldo"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = "EUR"
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: ParkeeractieCoordinator) -> None:
        super().__init__(coordinator, "saldo")

    @property
    def native_value(self) -> float | None:
        return self.coordinator.data.saldo


class TimeRemainingSensor(ParkeeractieEntity, SensorEntity):
    """Remaining time balance of the permit."""

    _attr_translation_key = "time_remaining"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.HOURS
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: ParkeeractieCoordinator) -> None:
        super().__init__(coordinator, "time_remaining")

    @property
    def native_value(self) -> float:
        minutes = time_balance(self.coordinator.data)
        return 0 if minutes is None else round(minutes / 60, 2)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        minutes = time_balance(self.coordinator.data)
        return {
            "raw": minutes_to_raw(minutes) or "00:00:00",
            "time_applicable": minutes is not None,
        }


class ActiveSessionsSensor(ParkeeractieEntity, SensorEntity):
    """Number of running and planned sessions."""

    _attr_translation_key = "active_sessions"

    def __init__(self, coordinator: ParkeeractieCoordinator) -> None:
        super().__init__(coordinator, "active_sessions")

    @property
    def native_value(self) -> int:
        return len(self.coordinator.data.sessions)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "sessions": [
                {
                    "plate": s.plate,
                    "name": s.name,
                    "start": s.start and s.start.isoformat(),
                    "end": s.end and s.end.isoformat(),
                    "active": s.active,
                }
                for s in self.coordinator.data.sessions
            ]
        }
