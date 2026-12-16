"""Assist intents for Parkeren Utrecht."""

# Sentences are not shipped with the integration: copy the files from
# `custom_sentences/` in the repository into the config directory.

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import override

import probatio as vol

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, intent, translation
from homeassistant.util import dt as dt_util

from . import get_coordinator
from .const import DEFAULT_DURATION_MINUTES, DOMAIN


async def async_setup_intents(hass: HomeAssistant) -> None:
    """Register the intents (called by the intent integration)."""
    intent.async_register(hass, StartSessionIntent())
    intent.async_register(hass, StopSessionIntent())


async def _respond(
    intent_obj: intent.Intent, action: Callable[[bool], Awaitable[str]]
) -> intent.IntentResponse:
    """Speak what action returns, or the reason it was refused."""
    # Assist replaces the text of a raised IntentHandleError with a generic
    # message, so a refusal is returned as an error response instead.
    response = intent_obj.create_response()
    language = intent_obj.language
    try:
        response.async_set_speech(await action(language.startswith("nl")))
    except HomeAssistantError as err:
        text = str(err)
        if err.translation_domain == DOMAIN and err.translation_key:
            texts = await translation.async_get_translations(
                intent_obj.hass, language, "exceptions", [DOMAIN]
            )
            key = f"component.{DOMAIN}.exceptions.{err.translation_key}.message"
            if key in texts:
                text = texts[key].format(**(err.translation_placeholders or {}))
        response.async_set_error(intent.IntentResponseErrorCode.FAILED_TO_HANDLE, text)
    return response


class StartSessionIntent(intent.IntentHandler):
    """Start parking for a saved favourite (spends balance)."""

    intent_type = "ParkeeractieStartSession"
    description = "Starts a paid parking session for a saved licence plate"
    slot_schema = {  # noqa: RUF012
        vol.Required("favorite"): cv.string,
        vol.Optional("hours"): cv.positive_int,
        vol.Optional("minutes"): cv.positive_int,
    }

    @override
    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        slots = self.async_validate_slots(intent_obj.slots)
        minutes = 60 * slots.get("hours", {}).get("value", 0) + slots.get(
            "minutes", {}
        ).get("value", 0)

        async def start(dutch: bool) -> str:  # noqa: FBT001
            coordinator = get_coordinator(intent_obj.hass, None)
            fav = coordinator.resolve_favorite(slots["favorite"]["value"])
            quote = await coordinator.async_start(
                fav.plate, minutes or DEFAULT_DURATION_MINUTES
            )
            who = fav.name or fav.plate
            until = dt_util.as_local(quote.end).strftime("%H:%M")
            cost = "" if quote.cost is None else f"{quote.cost:.2f}"
            # The site's own remarks (end time shortened, paid hours) are spoken too.
            note = f" {quote.message}" if quote.message else ""
            if dutch:
                return (
                    f"{who} is aangemeld tot {until}."
                    + (f" Kosten: {cost.replace('.', ',')} euro." if cost else "")
                    + note
                )
            return (
                f"Parking started for {who} until {until}."
                + (f" Cost: {cost} euro." if cost else "")
                + note
            )

        return await _respond(intent_obj, start)


class StopSessionIntent(intent.IntentHandler):
    """Stop parking for a favourite, or all sessions."""

    intent_type = "ParkeeractieStopSession"
    description = "Stops parking sessions"
    slot_schema = {vol.Optional("favorite"): cv.string}  # noqa: RUF012

    @override
    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        text = (
            self.async_validate_slots(intent_obj.slots).get("favorite", {}).get("value")
        )

        async def stop(dutch: bool) -> str:  # noqa: FBT001
            coordinator = get_coordinator(intent_obj.hass, None)
            stopped = await coordinator.async_stop(text)
            who = text or ", ".join(stopped)
            return f"{who} is afgemeld." if dutch else f"Parking stopped for {who}."

        return await _respond(intent_obj, stop)
