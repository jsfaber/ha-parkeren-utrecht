"""
Client for the Utrecht parking site (parkeerapp.utrecht.nl).

The site is a server-rendered app. Login is a form POST; everything after
that is authenticated by the session cookie. The session lasts 7 minutes,
does not slide, and can only be extended during its last 2 minutes.

This module has no Home Assistant imports.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
import html as ihtml
import json
import logging
import math
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin

from aiohttp import ClientTimeout

from .const import BASE_URL, HEADERS

if TYPE_CHECKING:
    from aiohttp import ClientSession

_LOGGER = logging.getLogger(__name__)

_TIMEOUT = ClientTimeout(total=30)
_AJAX = {
    "X-Requested-With": "XMLHttpRequest",
    "Accept": "application/json, text/javascript, */*; q=0.01",
}
_JSON = {**_AJAX, "Content-Type": "application/json; charset=utf-8"}
# The site only extends a session that has less than this many seconds left.
_EXTEND_BELOW = 120

# `<name>.init(['<n>', ]'<json>')` as the site's pages embed their models.
_INIT_RE = re.compile(
    r"(?P<name>\w+)\.init\(\s*(?:[^,'\"()]+,\s*)?(?P<q>['\"])(?P<payload>\{.*?\})(?P=q)\s*\)",
    re.DOTALL,
)
_CSRF_INPUT_RE = re.compile(r"<input[^>]*__RequestVerificationToken[^>]*>")
_VALUE_RE = re.compile(r'value="([^"]*)"')
_MS_DATE_RE = re.compile(r"/Date\((-?\d+)(?:[+-]\d{4})?\)/")

# Fields the site's JavaScript copies from GetBalanceInfo / CalculateBalance
# into its addItem model (planSessionBase.js).
_BALANCE_INFO_FIELDS = (
    "unlimitedAndFreePermit",
    "isTimeUnlimited",
    "isZeroCost",
    "permitProductId",
    "previousPermitProductId",
    "isPermitOwner",
    "canAddLp",
    "saldo",
    "moneyBefore",
    "timeBefore",
)
_CALCULATE_FIELDS = (
    "garageSessionMessage",
    "totalDurationMinutes",
    "totalDiscountCost",
    "totalStreetCost",
    "timeAfter",
    "moneyAfter",
    "discountCost",
    "streetCost",
    "timeCost",
    "moneyBefore",
    "timeBefore",
    "overTimeLimitText",
    "newEndTimeString",
    "overTimeLimit",
    "overMoneyLimit",
    "insufficientResources",
    "insufficientResourcesText",
    "balanceResetTime",
    "paidRegimePeriodMessage",
    "overSessionHourLimit",
    "overSessionHourLimitText",
    "maxStartEndSessionSpanOverLimit",
    "maxStartEndSessionSpanOverLimitText",
    "endTimeAdjusted",
    "endTimeAdjustedText",
    "gapTooShortMessage",
    "gapNotPassed",
    "planSessionMoneyColumnVisible",
    "saldo",
    "discountPercentage",
)
_QUOTE_MESSAGE_FIELDS = (
    "endTimeAdjustedText",
    "overTimeLimitText",
    "overSessionHourLimitText",
    "maxStartEndSessionSpanOverLimitText",
    "paidRegimePeriodMessage",
)


class ParkeeractieError(Exception):
    """Base error. str(err) is safe to show to the user."""


class AuthError(ParkeeractieError):
    """E-mail or password was rejected."""


class CaptchaRequiredError(ParkeeractieError):
    """The site demands a reCAPTCHA, so an automated login is impossible."""


class RefusedError(ParkeeractieError):
    """The site refused a request; str(err) is the site's own message."""


class _NotLoggedInError(ParkeeractieError):
    """The site answered as if we were not logged in."""

    def __init__(self) -> None:
        super().__init__("The parking site ended the login session unexpectedly")


@dataclass(frozen=True, slots=True)
class Permit:
    """A parking permit (parkeerproduct)."""

    id: int
    name: str
    time_balance_minutes: int | None
    unlimited_time: bool


@dataclass(frozen=True, slots=True)
class Favorite:
    """A licence plate saved in the account, with its description."""

    plate: str
    name: str | None


@dataclass(frozen=True, slots=True)
class ParkingSession:
    """A running or planned parking session."""

    id: int
    plate: str
    name: str | None
    start: datetime | None
    end: datetime | None
    active: bool


@dataclass(frozen=True, slots=True)
class Overview:
    """Everything one poll returns."""

    saldo: float | None
    permits: tuple[Permit, ...]
    favorites: tuple[Favorite, ...]
    sessions: tuple[ParkingSession, ...]


@dataclass(frozen=True, slots=True)
class Quote:
    """What a session costs, as calculated by the site before starting it."""

    plate: str
    start: datetime
    end: datetime
    duration_minutes: int | None
    cost: float | None
    saldo: float | None
    message: str | None
    started: bool


class ParkeeractieClient:
    """Talks to the parking site. One instance per account."""

    def __init__(
        self,
        session: ClientSession,
        username: str,
        password: str,
        base_url: str = BASE_URL,
    ) -> None:
        """
        Store the session and credentials; does no I/O.

        `session` must have its own cookie jar (not Home Assistant's shared one).
        """
        self._session = session
        self._username = username
        self._password = password
        self._base = base_url.rstrip("/")
        self._lock = asyncio.Lock()
        self._location: str | None = None  # Location header of the last response
        self._last = ""  # the last request and its answer, for error messages

    async def login(self) -> None:
        """
        Log in with the form.

        Raises AuthError on rejected credentials, CaptchaRequiredError when
        the site shows a captcha.
        """
        async with self._lock:
            await self._login()

    async def fetch_overview(self) -> Overview:
        """
        Return balance, permits, saved plates and current sessions.

        Reuses the session cookie: extends the session when it is in its last
        2 minutes, logs in again only when it has expired.
        """
        return await self._run(self._fetch_overview)

    async def start_session(
        self,
        plate: str,
        end: datetime,
        *,
        permit_id: int | None = None,
        dry_run: bool = False,
    ) -> Quote:
        """
        Start a session from now until `end` (timezone-aware) for `plate`.

        Always asks the site for the cost first. Raises RefusedError when the
        site refuses (no balance, no time, overlap, outside paid hours, ...).
        With dry_run=True nothing is started and Quote.started is False.
        """
        plate = plate.strip()
        if not plate:
            msg = "No licence plate given"
            raise ValueError(msg)
        if end.tzinfo is None:
            msg = "end must be timezone-aware"
            raise ValueError(msg)
        start = _to_minute(datetime.now(UTC))
        end = _to_minute(end)
        if end <= start:
            msg = "end must be at least one minute from now"
            raise ValueError(msg)
        return await self._run(
            lambda: self._start_session(plate, start, end, permit_id, dry_run)
        )

    async def stop_session(self, session_id: int) -> None:
        """Stop a running session or cancel a planned one."""

        async def stop() -> None:
            result = await self._post_json(
                "/Customer/SessionsOverview/StopParkingSession",
                {"parkingSessionId": session_id},
            )
            if isinstance(result, dict) and result.get("successful") is False:
                raise RefusedError(
                    _notifications(result) or "The site did not stop the session"
                )

        await self._run(stop)

    # --- session handling -------------------------------------------------

    async def _run[T](self, operation: Callable[[], Awaitable[T]]) -> T:
        """Run one public operation with a live session, serialised."""
        async with self._lock:
            await self._ensure_session()
            try:
                return await operation()
            except _NotLoggedInError:
                _LOGGER.debug("Session lost during request, logging in again")
                await self._login()
                try:
                    return await operation()
                except _NotLoggedInError as err:
                    # Name the request, or this is impossible to diagnose.
                    raise ParkeeractieError(f"{err} ({self._last})") from None

    async def _ensure_session(self) -> None:
        # ponytail: keep-alive rides on the 6-minute poll; a manual start
        # mid-interval can push a later poll past the extend window, which
        # costs one extra login. A dedicated keep-alive timer would fix that.
        status, text = await self._request(
            "GET", "/General/GetExpirationTimeInSeconds", headers=_AJAX
        )
        seconds: Any = None
        if status == 200:
            try:
                seconds = json.loads(text)
            except ValueError:
                seconds = None
        if (
            not isinstance(seconds, int | float)
            or isinstance(seconds, bool)
            or seconds <= 0
        ):
            await self._login()
        elif seconds < _EXTEND_BELOW:
            try:
                await self._post_json(
                    "/General/ExtendTicketExpirationTime", "{'showNotification':false}"
                )
            except _NotLoggedInError:
                await self._login()

    async def _login(self) -> None:
        status, text = await self._request("GET", "/", follow=True)
        payloads = _payloads(text)
        if _plan_model(payloads) is not None:
            return  # The cookie was still good.
        login = payloads.get("login")
        token_input = _CSRF_INPUT_RE.search(text)
        token = token_input and _VALUE_RE.search(token_input.group(0))
        if status != 200 or login is None or not token:
            raise ParkeeractieError(
                f"The parking site's login page was not recognised (HTTP {status})"
            )
        _raise_if_captcha(login)
        form = {
            "__RequestVerificationToken": ihtml.unescape(token.group(1)),
            "Email": self._username,
            "Password": self._password,
            "ReturnUrl": login.get("returnUrl") or "",
            "ShowCaptcha": "False",
            "ScreenWidth": "1920",
            "ScreenHeight": "1080",
        }
        status, text = await self._request("POST", "/", data=form)
        if status in (301, 302, 303):
            # Go where the site sends us, as a browser does; the login may only
            # be completed there. Done by hand so the password is never re-sent
            # (a 307/308 would) and never leaves this site.
            target = urljoin(f"{self._base}/", self._location or "/")
            if not target.startswith(f"{self._base}/"):
                msg = "The parking site redirected the login to another site"
                raise ParkeeractieError(msg)
            status, text = await self._request(
                "GET", target[len(self._base) :], follow=True
            )
        payloads = _payloads(text)
        if _plan_model(payloads) is not None:
            return
        login = payloads.get("login")
        if status == 200 and login is not None:
            _raise_if_captcha(login)
            msg = "The parking site rejected the login"
            raise AuthError(
                f"{msg}: {reason}" if (reason := _notifications(login)) else msg
            )
        raise ParkeeractieError(
            f"Unexpected answer from the parking site after login (HTTP {status})"
        )

    # --- operations -------------------------------------------------------

    async def _fetch_overview(self) -> Overview:
        saldo, permits = await self._get_saldo()
        _model, area = await self._get_plan_model()
        favorites: dict[str, Favorite] = {}
        for permit in permits:
            for favorite in await self._get_favorites(area, permit.id):
                favorites.setdefault(favorite.plate, favorite)
        return Overview(
            saldo=saldo,
            permits=permits,
            favorites=tuple(favorites.values()),
            sessions=await self._get_sessions(),
        )

    async def _start_session(
        self,
        plate: str,
        start: datetime,
        end: datetime,
        permit_id: int | None,
        dry_run: bool,  # noqa: FBT001
    ) -> Quote:
        permit_ids = [permit.id for permit in (await self._get_saldo())[1]]
        # The plan page is loaded right before its own requests, as a browser does.
        model, area = await self._get_plan_model()
        add: dict[str, Any] = dict(model["addItem"])

        if permit_id is None:
            if len(permit_ids) != 1:
                msg = "This account has several permits; choose one"
                if not permit_ids:
                    msg = "This account has no parking permit"
                raise RefusedError(msg)
            permit_id = permit_ids[0]
        elif permit_id not in permit_ids:
            raise RefusedError(f"Permit {permit_id} is not in this account")
        add["permitId"] = permit_id

        result = await self._post_json(f"/{area}/PlanSession/GetBalanceInfo", add)
        data = _successful_data(result, "The site refused this permit")
        add.update({k: data[k] for k in _BALANCE_INFO_FIELDS if k in data})

        add["lp"] = plate
        add["timeStart"] = _to_json_date(start)
        add["timeEnd"] = _to_json_date(end)
        result = await self._post_json(f"/{area}/PlanSession/CalculateBalance", add)
        if isinstance(result, dict) and result.get("successful") is False:
            raise RefusedError(
                _text(result.get("msg")) or "The site cannot calculate this session"
            )
        data = _successful_data(result, "The site cannot calculate this session")
        # The site's own UI only enables Start when insufficientResources is
        # false and gapNotPassed is not set (planSessionBase.js).
        if data.get("insufficientResources") not in (False, 0):
            raise RefusedError(
                _text(data.get("insufficientResourcesText"))
                or "Not enough balance for this session"
            )
        if data.get("gapNotPassed"):
            raise RefusedError(
                _text(data.get("gapTooShortMessage"))
                or "Too soon after the previous session for this plate"
            )
        add.update({k: data[k] for k in _CALCULATE_FIELDS if k in data})
        duration = _number(data.get("totalDurationMinutes"))
        messages = [_text(data.get(k)) for k in _QUOTE_MESSAGE_FIELDS]
        quote = Quote(
            plate=plate,
            start=start,
            end=end,
            duration_minutes=None if duration is None else int(duration),
            cost=_number(data.get("totalDiscountCost")),
            saldo=_number(data.get("saldo")),
            message=" ".join(m for m in messages if m) or None,
            started=not dry_run,
        )
        if dry_run:
            return quote

        add["currentPermitId"] = add["permitId"]
        add["saveMode"] = True
        # planSession.js posts this one to a fixed 'Customer/' path.
        result = await self._post_json("/Customer/PlanSession/StartParkingSession", add)
        if not isinstance(result, dict):
            msg = "Unclear answer from the site; check the app whether parking started"
            raise ParkeeractieError(msg)
        if result.get("successful") is not True:
            raise RefusedError(
                _notifications(result) or "The site did not start the session"
            )
        return quote

    async def _get_plan_model(self) -> tuple[dict[str, Any], str]:
        payloads = await self._get_page("/Customer/PlanSession/Index/")
        model = _plan_model(payloads)
        if model is None:
            msg = "The parking site's plan page was not recognised"
            raise ParkeeractieError(msg)
        area = next(
            (
                p["area"].strip("/")
                for p in (model, *payloads.values())
                if isinstance(p.get("area"), str) and p["area"].strip("/")
            ),
            "Customer",
        )
        return model, area

    async def _get_saldo(self) -> tuple[float | None, tuple[Permit, ...]]:
        """Return the money balance and the permits from the Saldo page."""
        payloads = await self._get_page("/Customer/Saldo/Index/")
        model = next(
            (p for p in payloads.values() if isinstance(p.get("permits"), list)), None
        )
        if model is None:
            msg = "Unexpected permit list from the parking site"
            raise ParkeeractieError(msg)
        permits = []
        for row in model["permits"]:
            try:
                permit_id = int(row["permitId"])
            except KeyError, TypeError, ValueError:
                _LOGGER.debug("Skipping a permit row without permitId")
                continue
            balance = _number(row.get("timeBalance"))
            permits.append(
                Permit(
                    id=permit_id,
                    name=_text(row.get("permitName"))
                    or _text(row.get("permitNumber"))
                    or str(permit_id),
                    time_balance_minutes=None if balance is None else int(balance),
                    unlimited_time=row.get("unlimitedTimeBalance") is True,
                )
            )
        return _number(model.get("moneyBalance")), tuple(permits)

    async def _get_favorites(self, area: str, permit_id: int) -> list[Favorite]:
        result = await self._post_json(
            f"/{area}/PlanSession/GetLicensePlates", {"permitId": permit_id}
        )
        rows = result.get("licensePlates") if isinstance(result, dict) else None
        if not isinstance(rows, list):
            _LOGGER.debug("No licence plate list for a permit")
            return []
        return [
            Favorite(plate=plate, name=_text(row.get("comment")))
            for row in rows
            if isinstance(row, dict) and (plate := _text(row.get("licensePlate")))
        ]

    async def _get_sessions(self) -> tuple[ParkingSession, ...]:
        # The page is loaded before every request for its rows, as a browser does.
        payloads = await self._get_page("/Customer/SessionsOverview/Index/")
        sessions_filter = next(
            (
                p["parkingSessionsFilter"]
                for p in payloads.values()
                if isinstance(p.get("parkingSessionsFilter"), dict)
            ),
            None,
        )
        if sessions_filter is None:
            msg = "The parking site's sessions page was not recognised"
            raise ParkeeractieError(msg)
        form = {"skip": "0", "take": "10", "requireTotalCount": "true"}
        for key, value in sessions_filter.items():
            form[key] = _form_value(value)
        status, text = await self._request(
            "POST",
            "/Customer/SessionsOverview/GetParkingSessions/",
            data=form,
            headers=_AJAX,
        )
        result = _json(status, text)
        rows = result.get("data") if isinstance(result, dict) else None
        if not isinstance(rows, list):
            msg = "Unexpected session list from the parking site"
            raise ParkeeractieError(msg)
        sessions = (_parse_session(row) for row in rows)
        return tuple(s for s in sessions if s is not None)

    # --- HTTP -------------------------------------------------------------

    async def _request(
        self,
        method: str,
        path: str,
        *,
        data: Any = None,
        headers: dict[str, str] | None = None,
        follow: bool = False,
    ) -> tuple[int, str]:
        """Do one request; log only method, path and status."""
        async with self._session.request(
            method,
            self._base + path,
            data=data,
            headers={**HEADERS, "Referer": f"{self._base}/", **(headers or {})},
            allow_redirects=follow,
            timeout=_TIMEOUT,
        ) as resp:
            text = await resp.text()
            self._location = resp.headers.get("Location")
            self._last = f"{method} {_no_query(path)} answered HTTP {resp.status}"
            if self._location:
                self._last += f" to {_no_query(self._location)}"
            _LOGGER.debug("%s %s -> %s", method, path, resp.status)
            if 300 <= resp.status < 400 and "/error" in (self._location or "").lower():
                raise ParkeeractieError(
                    f"The parking site reported an error ({self._last})"
                )
            return resp.status, text

    async def _get_page(self, path: str) -> dict[str, dict[str, Any]]:
        status, text = await self._request("GET", path)
        _raise_if_logged_out(status, text)
        if status != 200:
            raise ParkeeractieError(f"The parking site answered HTTP {status}")
        return _payloads(text)

    async def _get_json(self, path: str) -> Any:
        return _json(*await self._request("GET", path, headers=_AJAX))

    async def _post_json(self, path: str, payload: Any) -> Any:
        body = payload if isinstance(payload, str) else json.dumps(payload)
        return _json(*await self._request("POST", path, data=body, headers=_JSON))


# --- parsing helpers -------------------------------------------------------


def _no_query(url: str) -> str:
    return url.split("?", maxsplit=1)[0]


def _raise_if_logged_out(status: int, text: str) -> None:
    if 300 <= status < 400 or status in (401, 403) or "login.init(" in text:
        raise _NotLoggedInError


def _json(status: int, text: str) -> Any:
    _raise_if_logged_out(status, text)
    if status != 200:
        raise ParkeeractieError(f"The parking site answered HTTP {status}")
    try:
        return json.loads(text)
    except ValueError as err:
        msg = "The parking site sent an unreadable answer"
        raise ParkeeractieError(msg) from err


def _load_relaxed(s: str) -> Any:
    """Parse a page's embedded JSON, which may be HTML- or JS-escaped."""
    s1 = ihtml.unescape(s)
    for candidate in (
        s1,
        s1.replace(r"\\", "\\").replace(r"\"", '"').replace(r"\'", "'"),
    ):
        try:
            return json.loads(candidate)
        except ValueError:
            continue
    return json.loads(s1.encode("utf-8").decode("unicode_escape"))


def _payloads(page: str) -> dict[str, dict[str, Any]]:
    """Return the JSON models a page passes to `<name>.init(...)`, by name."""
    found: dict[str, dict[str, Any]] = {}
    for match in _INIT_RE.finditer(page):
        try:
            payload = _load_relaxed(match.group("payload"))
        except ValueError, UnicodeError:
            _LOGGER.debug("Unreadable %s.init payload", match.group("name"))
            continue
        if isinstance(payload, dict):
            found.setdefault(match.group("name"), payload)
    return found


def _plan_model(payloads: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """Return the payload with the plan-session model (`addItem`), if any."""
    for name in ("planSession", "customerLayout", *payloads):
        payload = payloads.get(name)
        if payload is not None and isinstance(payload.get("addItem"), dict):
            return payload
    return None


def _raise_if_captcha(login: dict[str, Any]) -> None:
    if login.get("showCaptcha") or login.get("ShowCaptcha"):
        msg = "The parking site asks for a captcha; log in once in a browser"
        raise CaptchaRequiredError(msg)


def _successful_data(result: Any, fallback: str) -> dict[str, Any]:
    if not isinstance(result, dict):
        raise ParkeeractieError(fallback)
    if result.get("successful") is not True:
        raise RefusedError(_notifications(result) or fallback)
    data = result.get("data")
    if not isinstance(data, dict):
        raise ParkeeractieError(fallback)
    return data


def _notifications(result: dict[str, Any]) -> str:
    notes = result.get("notifications")
    if not isinstance(notes, list):
        return ""
    texts = (_text(n.get("message")) for n in notes if isinstance(n, dict))
    return " ".join(t for t in texts if t)


def _text(value: Any) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        number = float(
            value.strip().replace(",", ".") if isinstance(value, str) else value
        )
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _form_value(value: Any) -> str:
    """Serialise like jQuery's $.param after ko.toJS (null as empty)."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _to_minute(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(second=0, microsecond=0)


def _to_json_date(moment: datetime) -> str:
    """Format like a browser's Date.toJSON(): UTC with milliseconds and Z."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _parse_date(value: Any) -> datetime | None:
    """Parse ISO (naive means UTC) or `/Date(ms)/`; None when unreadable."""
    if not isinstance(value, str):
        return None
    try:
        if match := _MS_DATE_RE.fullmatch(value.strip()):
            return datetime.fromtimestamp(int(match.group(1)) / 1000, UTC)
        moment = datetime.fromisoformat(value.strip())
    except ValueError, OverflowError, OSError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _parse_session(row: Any) -> ParkingSession | None:
    if not isinstance(row, dict):
        return None
    session_id, plate = row.get("id"), _text(row.get("lp"))
    if isinstance(session_id, bool) or plate is None:
        return None
    try:
        session_id = int(session_id)
    except TypeError, ValueError:
        _LOGGER.debug("Skipping a session row without a usable id")
        return None
    return ParkingSession(
        id=session_id,
        plate=plate,
        name=_text(row.get("lpDescription")),
        start=_parse_date(row.get("timeStartUtc")),
        end=_parse_date(row.get("timeEndUtc")),
        active=row.get("isActive") is True,
    )
