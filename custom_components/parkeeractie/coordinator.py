"""Coordinator for Parkeren Utrecht."""

from __future__ import annotations

from datetime import timedelta
import logging
import re

from aiohttp import ClientError

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    AuthError,
    Favorite,
    Overview,
    ParkeeractieClient,
    ParkeeractieError,
    Quote,
)
from .const import (
    DEFAULT_DURATION_MINUTES,
    DOMAIN,
    MAX_DURATION_MINUTES,
    UPDATE_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)

# Errors of the site client; str(err) is safe to show.
CLIENT_ERRORS = (ParkeeractieError, ClientError, TimeoutError)

type ParkeeractieConfigEntry = ConfigEntry[ParkeeractieCoordinator]


def plate_key(plate: str) -> str:
    """Normalise a licence plate for comparison: no spaces or dashes, any case."""
    return re.sub(r"[\s-]", "", plate).casefold()


class ParkeeractieCoordinator(DataUpdateCoordinator[Overview]):
    """Fetches the account overview and starts and stops sessions."""

    config_entry: ParkeeractieConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ParkeeractieConfigEntry,
        client: ParkeeractieClient,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self.client = client
        # UI state of the favourite select and duration number.
        self.selected_plate: str | None = None
        self.duration_minutes = DEFAULT_DURATION_MINUTES

    async def _async_update_data(self) -> Overview:
        try:
            overview = await self.client.fetch_overview()
        except AuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except CLIENT_ERRORS as err:
            raise UpdateFailed(str(err)) from err
        plates = [fav.plate for fav in overview.favorites]
        if self.selected_plate not in plates:
            self.selected_plate = plates[0] if plates else None
        return overview

    def resolve_favorite(self, text: str) -> Favorite:
        """Find a saved favourite by its name or plate; refuse anything else."""
        wanted = text.strip().casefold()
        for fav in self.data.favorites:
            if (fav.name and fav.name.strip().casefold() == wanted) or plate_key(
                fav.plate
            ) == plate_key(text):
                return fav
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="unknown_favorite",
            translation_placeholders={
                "favorite": text,
                "known": ", ".join(f.name or f.plate for f in self.data.favorites)
                or "-",
            },
        )

    async def async_start(
        self, text: str, duration_minutes: int, *, dry_run: bool = False
    ) -> Quote:
        """Start a session for a saved favourite from now on (spends balance)."""
        if not 1 <= duration_minutes <= MAX_DURATION_MINUTES:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_duration",
                translation_placeholders={"max": str(MAX_DURATION_MINUTES)},
            )
        fav = self.resolve_favorite(text)
        end = dt_util.utcnow() + timedelta(minutes=duration_minutes)
        try:
            quote = await self.client.start_session(fav.plate, end, dry_run=dry_run)
        except CLIENT_ERRORS as err:
            raise HomeAssistantError(str(err)) from err
        if not dry_run:
            await self.async_request_refresh()
        return quote

    async def async_stop(self, text: str | None) -> list[str]:
        """Stop the sessions of a favourite, or all sessions when text is None."""
        # Sessions started elsewhere (the app) since the last poll count too.
        await self.async_refresh()
        sessions = self.data.sessions
        if text is not None:
            key = plate_key(self.resolve_favorite(text).plate)
            sessions = tuple(s for s in sessions if plate_key(s.plate) == key)
        if not sessions:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="nothing_to_stop"
            )
        stopped: list[str] = []
        try:
            for session in sessions:
                await self.client.stop_session(session.id)
                stopped.append(session.plate)
        except CLIENT_ERRORS as err:
            raise HomeAssistantError(str(err)) from err
        finally:
            if stopped:
                await self.async_request_refresh()
        return stopped
