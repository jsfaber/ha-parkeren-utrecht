"""Tests for the site client against a local fake of parkeerapp.utrecht.nl."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import json
import logging
import re
from typing import Any

from aiohttp import ClientSession, CookieJar, web
from aiohttp.test_utils import TestServer
import pytest

from custom_components.parkeeractie.api import (
    AuthError,
    CaptchaRequiredError,
    Favorite,
    ParkeeractieClient,
    ParkeeractieError,
    RefusedError,
)

EMAIL = "user@example.com"
PASSWORD = "s3cret-Pa55word"
CSRF = "csrf-token-123"
Z_DATE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:00\.000Z$")
LOGIN_PATH = "/Account/Login"
PLAN_PATH = "/Customer/PlanSession/Index/"
FINISH_PATH = "/Account/FinishLogin"
SALDO_PATH = "/Customer/Saldo/Index/"
ERROR_PATH = "/Error/Error"
SESSIONS_PATH = "/Customer/SessionsOverview/Index/"
# Requests the real site only answers after their own page was loaded.
NEEDS_PAGE = {"/Customer/SessionsOverview/GetParkingSessions/": SESSIONS_PATH}
FILTER = {"cstId": 5, "vstId": None, "searchString": None, "pageSize": 10}
PLATES = {
    11: [
        {"licensePlate": "AB-123-C", "comment": "Oma's auto"},
        {"licensePlate": "XX-99-YY", "comment": ""},
    ],
    12: [{"licensePlate": "AB-123-C", "comment": "duplicate"}],
}
# Paths that answer with a FakeSite attribute.
ANSWERS = {
    "/General/GetExpirationTimeInSeconds": "seconds_left",
    "/Customer/SessionsOverview/GetParkingSessions/": "sessions",
    "/Customer/PlanSession/GetBalanceInfo": "balance_info",
    "/Customer/PlanSession/CalculateBalance": "calculate",
    "/Customer/PlanSession/StartParkingSession": "start_result",
    "/Customer/SessionsOverview/StopParkingSession": "stop_result",
}


def _init(name: str, payload: Any, prefix: str = "") -> str:
    """Embed a model the way the real pages do: JS string, escaped quotes."""
    body = json.dumps(payload).replace('"', '\\"').replace("'", "\\'")
    return f"{name}.init({prefix}'{body}');"


@dataclass
class FakeSite:
    """State of the fake site; tests tweak it and inspect what was sent."""

    seconds_left: Any = 300.0
    show_captcha: bool = False
    valid_tokens: set[str] = field(default_factory=set)
    pending_tokens: set[str] = field(default_factory=set)
    pages_seen: set[str] = field(default_factory=set)
    password_posts: int = 0
    extend_calls: int = 0
    permits: list[Any] = field(
        default_factory=lambda: [
            {
                "permitId": 11,
                "permitName": "Bezoekersvergunning",
                "permitNumber": "BZ-1",
                "timeBalance": 125,
                "unlimitedTimeBalance": False,
            }
        ]
    )
    sessions: list[Any] = field(default_factory=list)
    balance_info: dict[str, Any] = field(
        default_factory=lambda: {
            "successful": True,
            "data": {"saldo": 12.5, "isTimeUnlimited": False, "permitProductId": 7},
        }
    )
    calculate: dict[str, Any] = field(
        default_factory=lambda: {
            "successful": True,
            "msg": None,
            "data": {
                "totalDurationMinutes": 120,
                "totalDiscountCost": "2,40",
                "saldo": 12.5,
                "insufficientResources": False,
                "gapNotPassed": False,
                "endTimeAdjustedText": "",
                "paidRegimePeriodMessage": "Betaald parkeren tot 23:00.",
            },
        }
    )
    start_result: dict[str, Any] = field(
        default_factory=lambda: {"successful": True, "notifications": []}
    )
    stop_result: dict[str, Any] = field(
        default_factory=lambda: {"successful": True, "notifications": []}
    )
    posted: dict[str, list[Any]] = field(default_factory=dict)

    def authed(self, request: web.Request) -> bool:
        """Tell whether the request carries a live session cookie."""
        return request.cookies.get("auth") in self.valid_tokens

    def expire(self) -> None:
        """End every session, as the real site does after 420 s."""
        self.valid_tokens.clear()

    def login_page(self) -> web.Response:
        """Serve the login page like the real one (CSRF input + login.init)."""
        login = {"email": None, "returnUrl": None, "showCaptcha": self.show_captcha}
        page = (
            '<form action="/" method="post"><input name="__RequestVerificationToken"'
            f' type="hidden" value="{CSRF}" /></form><script>'
            "app.init('Er is iets misgegaan.', appRoot, 'nl-NL');"
            f"{_init('login', login)}</script>"
        )
        return web.Response(text=page, content_type="text/html")

    @web.middleware
    async def auth(self, request: web.Request, handler: Any) -> web.StreamResponse:
        """Redirect unauthenticated requests to the login page."""
        if request.path not in ("/", FINISH_PATH) and not self.authed(request):
            raise web.HTTPFound(LOGIN_PATH)
        return await handler(request)

    async def root_get(self, request: web.Request) -> web.StreamResponse:
        """Redirect when logged in, else serve the login page."""
        if self.authed(request):
            raise web.HTTPFound(PLAN_PATH)
        return self.login_page()

    async def root_post(self, request: web.Request) -> web.StreamResponse:
        """Check the login form; set a session cookie on success."""
        form = await request.post()
        self.password_posts += 1
        if (
            form.get("__RequestVerificationToken") == CSRF
            and form.get("Email") == EMAIL
            and form.get("Password") == PASSWORD
            and {"ReturnUrl", "ShowCaptcha", "ScreenWidth", "ScreenHeight"} <= set(form)
        ):
            token = f"t{self.password_posts}"
            self.pending_tokens.add(token)
            raise web.HTTPFound(f"{FINISH_PATH}?ticket={token}")
        return self.login_page()

    async def finish_login(self, request: web.Request) -> web.StreamResponse:
        """Hand out the session cookie at the redirect target, then go on."""
        token = request.query.get("ticket", "")
        if token not in self.pending_tokens:
            raise web.HTTPFound(LOGIN_PATH)
        self.pending_tokens.discard(token)
        self.valid_tokens.add(token)
        self.seconds_left = 420.0
        resp = web.HTTPFound(PLAN_PATH)
        resp.set_cookie("auth", token)
        raise resp

    async def page(self, request: web.Request) -> web.Response:
        """Serve the plan or sessions page with its embedded models."""
        if request.path == PLAN_PATH:
            model = {
                "area": "Customer",
                "customerId": 5,
                "addItem": {"permitId": 0, "lp": None, "saldo": 12.5, "x": 1},
            }
            body = _init("customerLayout", {"menu": []}, "5, ")
            body += _init("planSession", model)
        elif request.path == SALDO_PATH:
            body = _init("saldo", {"moneyBalance": 12.5, "permits": self.permits})
        else:
            body = _init("sessionsOverview", {"parkingSessionsFilter": FILTER})
        self.pages_seen.add(request.path)
        return web.Response(text=f"<script>{body}</script>", content_type="text/html")

    async def record(self, request: web.Request) -> Any:
        """Remember what was posted to a path and return it."""
        if request.content_type == "application/json":
            body = json.loads(await request.text())
        else:
            body = dict(await request.post())
        self.posted.setdefault(request.path, []).append(body)
        return body

    async def extend(self, request: web.Request) -> web.Response:
        """Reset the session to 420 s, but only in its last 2 minutes."""
        if await request.text() == "{'showNotification':false}":
            self.extend_calls += 1
            if self.seconds_left < 120:
                self.seconds_left = 420.0
        return web.json_response({"successful": True})

    async def plates(self, request: web.Request) -> web.Response:
        """Return the saved plates of one permit."""
        body = await self.record(request)
        rows = PLATES.get(body["permitId"], [])
        return web.json_response({"licensePlates": rows, "canAdd": True})

    async def answer(self, request: web.Request) -> web.Response:
        """Record the request and answer with the configured attribute."""
        name = ANSWERS[request.path]
        page = NEEDS_PAGE.get(request.path)
        if page and page not in self.pages_seen:
            # Like the real site: its error page, when the page was skipped.
            raise web.HTTPFound(ERROR_PATH)
        self.pages_seen.discard(page)
        if request.method == "POST":
            await self.record(request)
        value = getattr(self, name)
        if name == "sessions":
            value = {"recordsTotal": len(value), "data": value}
        return web.json_response(value)

    def app(self) -> web.Application:
        """Build the aiohttp app with the routes the client uses."""
        app = web.Application(middlewares=[self.auth])
        app.router.add_get("/", self.root_get)
        app.router.add_post("/", self.root_post)
        app.router.add_get(FINISH_PATH, self.finish_login)
        app.router.add_get(PLAN_PATH, self.page)
        app.router.add_get(SESSIONS_PATH, self.page)
        app.router.add_get(SALDO_PATH, self.page)
        app.router.add_post("/General/ExtendTicketExpirationTime", self.extend)
        app.router.add_post("/Customer/PlanSession/GetLicensePlates", self.plates)
        for path in ANSWERS:
            app.router.add_route("*", path, self.answer)
        return app


@pytest.fixture
def site() -> FakeSite:
    """Fresh fake site state."""
    return FakeSite()


@pytest.fixture
async def client(
    site: FakeSite,
    socket_enabled: None,  # pytest-socket: allow the 127.0.0.1 fake site
) -> AsyncIterator[ParkeeractieClient]:
    """Client wired to the fake site with its own cookie jar."""
    server = TestServer(site.app(), host="127.0.0.1")
    await server.start_server()
    session = ClientSession(cookie_jar=CookieJar(unsafe=True))
    try:
        yield ParkeeractieClient(
            session, EMAIL, PASSWORD, base_url=str(server.make_url("/"))
        )
    finally:
        await session.close()
        await server.close()


def _client_with_password(client: ParkeeractieClient, password: str) -> None:
    client._password = password


async def test_login_ok(client: ParkeeractieClient, site: FakeSite) -> None:
    """Login posts the form once and gets a session cookie."""
    await client.login()
    assert site.password_posts == 1
    assert site.valid_tokens


async def test_login_wrong_password(client: ParkeeractieClient, site: FakeSite) -> None:
    """The login page coming back means the credentials were rejected."""
    _client_with_password(client, "wrong")
    with pytest.raises(AuthError):
        await client.login()
    with pytest.raises(AuthError):
        await client.fetch_overview()


async def test_login_captcha(client: ParkeeractieClient, site: FakeSite) -> None:
    """A captcha on the login page stops before posting the password."""
    site.show_captcha = True
    with pytest.raises(CaptchaRequiredError):
        await client.login()
    assert site.password_posts == 0


async def test_session_is_reused(client: ParkeeractieClient, site: FakeSite) -> None:
    """While the session is valid there is no second password POST."""
    await client.fetch_overview()
    site.seconds_left = 200
    await client.fetch_overview()
    await client.fetch_overview()
    assert site.password_posts == 1
    assert site.extend_calls == 0


async def test_extend_only_below_120(
    client: ParkeeractieClient, site: FakeSite
) -> None:
    """The extend call is made only in the last two minutes."""
    await client.fetch_overview()
    site.seconds_left = 121
    await client.fetch_overview()
    assert site.extend_calls == 0
    site.seconds_left = 119.5
    await client.fetch_overview()
    assert site.extend_calls == 1
    assert site.seconds_left == 420
    assert site.password_posts == 1


async def test_login_reuses_live_cookie(
    client: ParkeeractieClient, site: FakeSite
) -> None:
    """An unreadable expiry answer with a live cookie does not post the password."""
    await client.fetch_overview()
    site.seconds_left = "not a number"
    await client.fetch_overview()
    assert site.password_posts == 1


async def test_relogin_after_expiry(client: ParkeeractieClient, site: FakeSite) -> None:
    """An expired session leads to exactly one new login."""
    await client.fetch_overview()
    site.expire()
    await client.fetch_overview()
    assert site.password_posts == 2


async def test_relogin_when_request_is_redirected(
    client: ParkeeractieClient, site: FakeSite
) -> None:
    """A redirect mid-operation logs in again and retries once."""
    await client.fetch_overview()
    original = site.authed
    calls = {"n": 0}

    def flaky(request: web.Request) -> bool:
        # Expiry check passes, then the session dies before the plan page.
        if request.path == "/Customer/PlanSession/Index/" and calls["n"] == 0:
            calls["n"] += 1
            site.expire()
        return original(request)

    site.authed = flaky  # type: ignore[method-assign]
    overview = await client.fetch_overview()
    assert overview.saldo == 12.5
    assert site.password_posts == 2


async def test_overview(client: ParkeeractieClient, site: FakeSite) -> None:
    """Saldo, permits, deduplicated favourites and sessions are parsed."""
    site.permits.append({"permitId": 12, "permitName": "Tweede", "timeBalance": None})
    site.permits.append({"permitName": "kapot"})
    site.sessions = [
        {
            "id": 1,
            "isActive": True,
            "lp": "AB-123-C",
            "lpDescription": "Oma's auto",
            "timeStartUtc": "2026-12-16T09:00:00",
            "timeEndUtc": "/Date(1797418800000)/",
        },
        {"id": "kapot", "lp": "ZZ-11-ZZ"},
        "not a row",
        {"id": 3, "isActive": False, "lp": "XX-99-YY", "timeStartUtc": "gisteren"},
    ]
    overview = await client.fetch_overview()

    assert overview.saldo == 12.5
    assert [(p.id, p.name, p.time_balance_minutes) for p in overview.permits] == [
        (11, "Bezoekersvergunning", 125),
        (12, "Tweede", None),
    ]
    assert overview.favorites == (
        Favorite("AB-123-C", "Oma's auto"),
        Favorite("XX-99-YY", None),
    )
    first, second = overview.sessions
    assert (first.id, first.plate, first.name, first.active) == (
        1,
        "AB-123-C",
        "Oma's auto",
        True,
    )
    assert first.start == datetime(2026, 12, 16, 9, tzinfo=UTC)
    assert first.end == datetime.fromtimestamp(1797418800, UTC)
    assert (second.id, second.start, second.end, second.active) == (
        3,
        None,
        None,
        False,
    )
    form = site.posted["/Customer/SessionsOverview/GetParkingSessions/"][0]
    assert form == {
        "skip": "0",
        "take": "10",
        "requireTotalCount": "true",
        "cstId": "5",
        "vstId": "",
        "searchString": "",
        "pageSize": "10",
    }


async def test_overview_without_sessions(
    client: ParkeeractieClient, site: FakeSite
) -> None:
    """An empty session list is fine."""
    overview = await client.fetch_overview()
    assert overview.sessions == ()


async def test_start_session(client: ParkeeractieClient, site: FakeSite) -> None:
    """Start sends the plate, permit and Z-formatted minute times."""
    end = datetime.now(UTC) + timedelta(hours=2)
    quote = await client.start_session("AB-123-C", end)

    balance = site.posted["/Customer/PlanSession/GetBalanceInfo"][0]
    assert balance["permitId"] == 11
    assert balance["x"] == 1  # the page's addItem template is passed through
    calc = site.posted["/Customer/PlanSession/CalculateBalance"][0]
    assert calc["permitProductId"] == 7
    (sent,) = site.posted["/Customer/PlanSession/StartParkingSession"]
    assert sent["lp"] == "AB-123-C"
    assert sent["permitId"] == sent["currentPermitId"] == 11
    assert Z_DATE.match(sent["timeStart"])
    assert sent["timeEnd"] == end.replace(second=0, microsecond=0).strftime(
        "%Y-%m-%dT%H:%M:00.000Z"
    )
    assert sent["totalDurationMinutes"] == 120
    assert quote.started is True
    assert quote.duration_minutes == 120
    assert quote.cost == 2.4
    assert quote.saldo == 12.5
    assert quote.message == "Betaald parkeren tot 23:00."


async def test_dry_run_never_starts(client: ParkeeractieClient, site: FakeSite) -> None:
    """dry_run calculates but never calls Start."""
    quote = await client.start_session(
        "AB-123-C", datetime.now(UTC) + timedelta(hours=1), dry_run=True
    )
    assert quote.started is False
    assert quote.cost == 2.4
    assert "/Customer/PlanSession/CalculateBalance" in site.posted
    assert "/Customer/PlanSession/StartParkingSession" not in site.posted


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            {"insufficientResources": True, "insufficientResourcesText": "Te weinig"},
            "Te weinig",
        ),
        ({"insufficientResources": None}, "Not enough balance for this session"),
        ({"gapNotPassed": True, "gapTooShortMessage": "Te kort"}, "Te kort"),
    ],
)
async def test_refused_on_calculation(
    client: ParkeeractieClient,
    site: FakeSite,
    change: dict[str, Any],
    message: str,
) -> None:
    """What the site's UI blocks on is refused, and Start is never called."""
    site.calculate["data"].update(change)
    with pytest.raises(RefusedError, match=message):
        await client.start_session("AB-123-C", datetime.now(UTC) + timedelta(hours=1))
    assert "/Customer/PlanSession/StartParkingSession" not in site.posted


async def test_refused_unsuccessful_calculation(
    client: ParkeeractieClient, site: FakeSite
) -> None:
    """An unsuccessful calculation carries the site's msg."""
    site.calculate = {"successful": False, "msg": "Buiten betaaltijden"}
    with pytest.raises(RefusedError, match="Buiten betaaltijden"):
        await client.start_session("AB-123-C", datetime.now(UTC) + timedelta(hours=1))
    assert "/Customer/PlanSession/StartParkingSession" not in site.posted


async def test_refused_balance_info(client: ParkeeractieClient, site: FakeSite) -> None:
    """An unsuccessful GetBalanceInfo stops before calculating."""
    site.balance_info = {
        "successful": False,
        "notifications": [{"message": "Vergunning verlopen"}],
    }
    with pytest.raises(RefusedError, match="Vergunning verlopen"):
        await client.start_session("AB-123-C", datetime.now(UTC) + timedelta(hours=1))
    assert "/Customer/PlanSession/CalculateBalance" not in site.posted


async def test_refused_start(client: ParkeeractieClient, site: FakeSite) -> None:
    """An unsuccessful Start raises with the joined notifications."""
    site.start_result = {
        "successful": False,
        "notifications": [{"message": "Overlap"}, {"message": "met sessie"}],
    }
    with pytest.raises(RefusedError, match=r"^Overlap met sessie$"):
        await client.start_session("AB-123-C", datetime.now(UTC) + timedelta(hours=1))
    site.start_result = {"notifications": []}
    with pytest.raises(RefusedError, match="did not start"):
        await client.start_session("AB-123-C", datetime.now(UTC) + timedelta(hours=1))


async def test_start_permit_choice(client: ParkeeractieClient, site: FakeSite) -> None:
    """Several permits need an explicit, known permit_id."""
    end = datetime.now(UTC) + timedelta(hours=1)
    site.permits.append({"permitId": 12, "permitName": "Tweede"})
    with pytest.raises(RefusedError, match="several permits"):
        await client.start_session("AB-123-C", end, dry_run=True)
    with pytest.raises(RefusedError, match="not in this account"):
        await client.start_session("AB-123-C", end, permit_id=99, dry_run=True)
    await client.start_session("AB-123-C", end, permit_id=12, dry_run=True)
    assert site.posted["/Customer/PlanSession/GetBalanceInfo"][0]["permitId"] == 12


async def test_start_rejects_bad_input(client: ParkeeractieClient) -> None:
    """Bad arguments fail before any request."""
    with pytest.raises(ValueError, match="timezone"):
        await client.start_session("AB-123-C", datetime.now() + timedelta(hours=1))  # noqa: DTZ005
    with pytest.raises(ValueError, match="one minute"):
        await client.start_session("AB-123-C", datetime.now(UTC))
    with pytest.raises(ValueError, match="plate"):
        await client.start_session(" ", datetime.now(UTC) + timedelta(hours=1))


async def test_stop_session(client: ParkeeractieClient, site: FakeSite) -> None:
    """Stop posts the session id; an unsuccessful answer is refused."""
    await client.stop_session(42)
    assert site.posted["/Customer/SessionsOverview/StopParkingSession"] == [
        {"parkingSessionId": 42}
    ]
    site.stop_result = {
        "successful": False,
        "notifications": [{"message": "Al gestopt"}],
    }
    with pytest.raises(RefusedError, match="Al gestopt"):
        await client.stop_session(42)


async def test_server_error_is_not_auth_error(
    client: ParkeeractieClient, site: FakeSite
) -> None:
    """A broken JSON answer is a plain error, not a re-auth trigger."""
    site.permits = {"unexpected": True}  # type: ignore[assignment]
    with pytest.raises(ParkeeractieError) as err:
        await client.fetch_overview()
    assert not isinstance(err.value, AuthError)


async def test_password_never_logged(
    client: ParkeeractieClient, site: FakeSite, caplog: pytest.LogCaptureFixture
) -> None:
    """Debug logging never contains the password or the cookie."""
    caplog.set_level(logging.DEBUG)
    await client.fetch_overview()
    await client.start_session(
        "AB-123-C", datetime.now(UTC) + timedelta(hours=1), dry_run=True
    )
    _client_with_password(client, "wrong")
    site.expire()
    with pytest.raises(AuthError):
        await client.fetch_overview()
    assert caplog.records
    for record in caplog.records:
        text = record.getMessage()
        assert PASSWORD not in text
        assert "wrong" not in text
        assert "t1" not in text.split()
