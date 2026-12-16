"""The Parkeren Utrecht integration."""

from __future__ import annotations

import probatio as vol

from homeassistant.const import (
    ATTR_CONFIG_ENTRY_ID,
    CONF_PASSWORD,
    CONF_USERNAME,
    Platform,
)
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.helpers import config_validation as cv, service
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import ParkeeractieClient
from .const import DEFAULT_DURATION_MINUTES, DOMAIN
from .coordinator import ParkeeractieConfigEntry, ParkeeractieCoordinator

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

START_SCHEMA = vol.Schema(
    {
        vol.Required("favorite"): cv.string,
        vol.Optional("duration", default=DEFAULT_DURATION_MINUTES): vol.Coerce(int),
        vol.Optional("dry_run", default=False): cv.boolean,
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
    }
)
STOP_SCHEMA = vol.Schema(
    {
        vol.Optional("favorite"): cv.string,
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
    }
)


def get_coordinator(
    hass: HomeAssistant, entry_id: str | None
) -> ParkeeractieCoordinator:
    """Return the coordinator of the given entry, or of the only loaded one."""
    entry: ParkeeractieConfigEntry = service.async_get_config_entry(
        hass, DOMAIN, entry_id
    )
    return entry.runtime_data


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions."""

    async def start_session(call: ServiceCall) -> ServiceResponse:
        coordinator = get_coordinator(hass, call.data.get(ATTR_CONFIG_ENTRY_ID))
        fav = coordinator.resolve_favorite(call.data["favorite"])
        quote = await coordinator.async_start(
            fav.plate, call.data["duration"], dry_run=call.data["dry_run"]
        )
        return {
            "plate": quote.plate,
            "name": fav.name,
            "start": quote.start.isoformat(),
            "end": quote.end.isoformat(),
            "duration_minutes": quote.duration_minutes,
            "cost": quote.cost,
            "saldo": quote.saldo,
            "message": quote.message,
            "started": quote.started,
        }

    async def stop_session(call: ServiceCall) -> ServiceResponse:
        coordinator = get_coordinator(hass, call.data.get(ATTR_CONFIG_ENTRY_ID))
        return {"stopped": await coordinator.async_stop(call.data.get("favorite"))}

    hass.services.async_register(
        DOMAIN, "start_session", start_session, START_SCHEMA, SupportsResponse.OPTIONAL
    )
    hass.services.async_register(
        DOMAIN, "stop_session", stop_session, STOP_SCHEMA, SupportsResponse.OPTIONAL
    )
    return True


async def async_setup_entry(
    hass: HomeAssistant, entry: ParkeeractieConfigEntry
) -> bool:
    """Set up an account from a config entry."""
    if entry.unique_id is None:
        # Entries from before 1.2.0 have no unique_id.
        hass.config_entries.async_update_entry(
            entry, unique_id=entry.data[CONF_USERNAME].strip().lower()
        )
    client = ParkeeractieClient(
        async_create_clientsession(hass),
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
    )
    coordinator = ParkeeractieCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: ParkeeractieConfigEntry
) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
