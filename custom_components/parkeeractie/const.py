"""Constants for the Parkeren Utrecht integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "parkeeractie"

BASE_URL: Final = "https://parkeerapp.utrecht.nl"
LOGIN_URL: Final = f"{BASE_URL}/"

# Sessions last 7 minutes and can be extended in their last 2, so each poll
# arrives in that window and keeps the session alive.
# ponytail: a manual start or stop mid-interval moves the next poll outside the
# extend window, which costs one extra login; a keep-alive timer would fix that.
UPDATE_INTERVAL: Final = timedelta(minutes=6)

DEFAULT_DURATION_MINUTES: Final = 60
MAX_DURATION_MINUTES: Final = 720

HEADERS: Final = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept-Language": "nl-NL,nl;q=0.9,en;q=0.8",
}
