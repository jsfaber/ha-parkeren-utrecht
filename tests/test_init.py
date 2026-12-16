"""Tests for the Home Assistant layer, with the site client mocked."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.parkeeractie.api import (
    AuthError,
    CaptchaRequiredError,
    Favorite,
    Overview,
    ParkingSession,
    Permit,
    Quote,
    RefusedError,
)
from custom_components.parkeeractie.const import DOMAIN
from custom_components.parkeeractie.intent import async_setup_intents
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er, intent
from homeassistant.util import dt as dt_util

START = datetime(2026, 12, 16, 9, 0, tzinfo=UTC)
OVERVIEW = Overview(
    saldo=12.5,
    permits=(
        Permit(id=1, name="Bezoek", time_balance_minutes=150, unlimited_time=False),
    ),
    favorites=(Favorite("AB-12-CD", "Oma"), Favorite("XY-99-ZZ", None)),
    sessions=(
        ParkingSession(
            7, "AB-12-CD", "Oma", START, START + timedelta(hours=1), active=True
        ),
        ParkingSession(8, "XY-99-ZZ", None, START, None, active=False),
    ),
)


async def fake_start(
    plate: str, end: datetime, *, permit_id: int | None = None, dry_run: bool = False
) -> Quote:
    return Quote(plate, dt_util.utcnow(), end, 90, 1.2, 11.3, None, not dry_run)


@pytest.fixture
def client() -> Iterator[MagicMock]:
    with patch(
        "custom_components.parkeeractie.ParkeeractieClient", autospec=True
    ) as cls:
        instance = cls.return_value
        instance.fetch_overview.return_value = OVERVIEW
        instance.start_session.side_effect = fake_start
        yield instance


@pytest.fixture
async def entry(hass: HomeAssistant, client: MagicMock) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="user@example.com",
        data={"username": "user@example.com", "password": "pw"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def entity_id(hass: HomeAssistant, entry: MockConfigEntry, domain: str, key: str):
    return er.async_get(hass).async_get_entity_id(
        domain, DOMAIN, f"{entry.entry_id}_{key}"
    )


def assert_end_in(end: datetime, minutes: int) -> None:
    expected = dt_util.utcnow() + timedelta(minutes=minutes)
    assert abs((end - expected).total_seconds()) < 5


async def test_entities(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """All entities load with sane states; the old unique ids are kept."""
    state = hass.states.get
    assert entry.state is ConfigEntryState.LOADED
    assert state(entity_id(hass, entry, "sensor", "saldo")).state == "12.5"
    remaining = state(entity_id(hass, entry, "sensor", "time_remaining"))
    assert remaining.state == "2.5"
    assert remaining.attributes["raw"] == "02:30:00"
    assert remaining.attributes["time_applicable"] is True
    problem = state(entity_id(hass, entry, "binary_sensor", "parkeren_problem"))
    assert problem.state == "off"
    assert problem.attributes["reason"] == "geen"
    sessions = state(entity_id(hass, entry, "sensor", "active_sessions"))
    assert sessions.state == "2"
    assert sessions.attributes["sessions"][0] == {
        "plate": "AB-12-CD",
        "name": "Oma",
        "start": "2026-12-16T09:00:00+00:00",
        "end": "2026-12-16T10:00:00+00:00",
        "active": True,
    }
    select = state(entity_id(hass, entry, "select", "favorite"))
    assert select.state == "Oma (AB-12-CD)"
    assert select.attributes["options"] == ["Oma (AB-12-CD)", "XY-99-ZZ"]
    assert state(entity_id(hass, entry, "number", "duration")).state == "60"
    assert state(entity_id(hass, entry, "button", "start_parking")).state == "unknown"
    assert state(entity_id(hass, entry, "button", "stop_parking")).state == "unknown"


async def test_auth_error_starts_reauth(hass: HomeAssistant, client: MagicMock) -> None:
    """A rejected password stops polling and asks for the password again."""
    client.fetch_overview.side_effect = AuthError("wrong password")
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="user@example.com",
        data={"username": "user@example.com", "password": "old"},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    [flow] = hass.config_entries.flow.async_progress()
    assert flow["context"]["source"] == SOURCE_REAUTH

    client.fetch_overview.side_effect = None
    with patch(
        "custom_components.parkeeractie.config_flow.ParkeeractieClient", autospec=True
    ):
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {"password": "new"}
        )
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert entry.data["password"] == "new"
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize("favorite", ["oma", "ab 12-cd"])
async def test_start_dry_run(
    hass: HomeAssistant, entry: MockConfigEntry, client: MagicMock, favorite: str
) -> None:
    """A favourite is found by name or plate; dry run passes plate and end."""
    response = await hass.services.async_call(
        DOMAIN,
        "start_session",
        {"favorite": favorite, "duration": 90, "dry_run": True},
        blocking=True,
        return_response=True,
    )
    client.start_session.assert_awaited_once()
    (plate, end), kwargs = client.start_session.await_args
    assert plate == "AB-12-CD"
    assert kwargs == {"dry_run": True}
    assert_end_in(end, 90)
    assert response["name"] == "Oma"
    assert response["started"] is False
    assert response["cost"] == 1.2


@pytest.mark.parametrize(
    "data",
    [
        {"favorite": "Opa"},  # not a saved favourite
        {"favorite": "Oma", "duration": 721},  # above the maximum
        {"favorite": "Oma", "duration": 0},
    ],
)
async def test_start_rejected(
    hass: HomeAssistant, entry: MockConfigEntry, client: MagicMock, data: dict
) -> None:
    """Unknown favourites and bad durations never reach the site."""
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "start_session", data, blocking=True)
    client.start_session.assert_not_called()


async def test_refusal_reaches_user(
    hass: HomeAssistant, entry: MockConfigEntry, client: MagicMock
) -> None:
    """The site's refusal text is the error of the action and of Assist."""
    client.start_session.side_effect = RefusedError("Onvoldoende saldo")
    with pytest.raises(HomeAssistantError, match="Onvoldoende saldo"):
        await hass.services.async_call(
            DOMAIN, "start_session", {"favorite": "Oma"}, blocking=True
        )
    await async_setup_intents(hass)
    response = await intent.async_handle(
        hass,
        "test",
        "ParkeeractieStartSession",
        {"favorite": {"value": "Oma"}},
        language="nl",
    )
    assert response.response_type is intent.IntentResponseType.ERROR
    assert response.speech["plain"]["speech"] == "Onvoldoende saldo"

    # Our own validation errors are spoken in the conversation language.
    response = await intent.async_handle(
        hass,
        "test",
        "ParkeeractieStartSession",
        {"favorite": {"value": "Opa"}},
        language="nl",
    )
    assert "geen opgeslagen favoriet" in response.speech["plain"]["speech"]


async def test_stop_all(
    hass: HomeAssistant, entry: MockConfigEntry, client: MagicMock
) -> None:
    """Without a favourite every current session is stopped."""
    response = await hass.services.async_call(
        DOMAIN, "stop_session", {}, blocking=True, return_response=True
    )
    assert [c.args for c in client.stop_session.await_args_list] == [(7,), (8,)]
    assert response == {"stopped": ["AB-12-CD", "XY-99-ZZ"]}


async def test_buttons_use_select_and_number(
    hass: HomeAssistant, entry: MockConfigEntry, client: MagicMock
) -> None:
    """The start button parks the selected favourite for the selected time."""
    await hass.services.async_call(
        "select",
        "select_option",
        {
            "entity_id": entity_id(hass, entry, "select", "favorite"),
            "option": "XY-99-ZZ",
        },
        blocking=True,
    )
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": entity_id(hass, entry, "number", "duration"), "value": 30},
        blocking=True,
    )
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": entity_id(hass, entry, "button", "start_parking")},
        blocking=True,
    )
    (plate, end), kwargs = client.start_session.await_args
    assert plate == "XY-99-ZZ"
    assert kwargs == {"dry_run": False}
    assert_end_in(end, 30)

    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": entity_id(hass, entry, "button", "stop_parking")},
        blocking=True,
    )
    client.stop_session.assert_awaited_once_with(8)


async def test_start_intent(
    hass: HomeAssistant, entry: MockConfigEntry, client: MagicMock
) -> None:
    """The start intent parks the favourite and names it in the answer."""
    await async_setup_intents(hass)
    response = await intent.async_handle(
        hass,
        "test",
        "ParkeeractieStartSession",
        {"favorite": {"value": "Oma"}, "hours": {"value": 2}},
        language="nl",
    )
    (plate, end), kwargs = client.start_session.await_args
    assert plate == "AB-12-CD"
    assert kwargs == {"dry_run": False}
    assert_end_in(end, 120)
    speech = response.speech["plain"]["speech"]
    assert speech.startswith("Oma is aangemeld tot ")
    assert speech.endswith("Kosten: 1,20 euro.")

    # The site's own remark (for example a shortened end time) is spoken too.
    client.start_session.side_effect = None
    client.start_session.return_value = Quote(
        "AB-12-CD",
        dt_util.utcnow(),
        end,
        30,
        None,
        None,
        "Eindtijd aangepast.",
        started=True,
    )
    response = await intent.async_handle(
        hass,
        "test",
        "ParkeeractieStartSession",
        {"favorite": {"value": "Oma"}},
        language="nl",
    )
    assert response.speech["plain"]["speech"].endswith(". Eindtijd aangepast.")

    response = await intent.async_handle(
        hass,
        "test",
        "ParkeeractieStopSession",
        {"favorite": {"value": "Oma"}},
        language="en",
    )
    assert response.speech["plain"]["speech"] == "Parking stopped for Oma."
    client.stop_session.assert_awaited_once_with(7)


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (AuthError("no"), "invalid_auth"),
        (CaptchaRequiredError("captcha"), "captcha_required"),
        (TimeoutError(), "cannot_connect"),
    ],
)
async def test_config_flow_errors(
    hass: HomeAssistant, error: Exception, key: str
) -> None:
    """Login failures in the config flow map to the form errors."""
    with patch(
        "custom_components.parkeeractie.config_flow.ParkeeractieClient", autospec=True
    ) as cls:
        cls.return_value.login.side_effect = error
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": "user"},
            data={"username": "user@example.com", "password": "pw"},
        )
    assert result["errors"] == {"base": key}
