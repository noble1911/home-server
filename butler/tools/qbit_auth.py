"""qBittorrent WebUI login helpers, shared by every caller.

qBittorrent 5.3 changed two things about ``POST /api/v2/auth/login``:

* success is ``204 No Content`` with an empty body (it used to be ``200 "Ok."``);
* the session cookie is ``QBT_SID_<port>`` (it used to be ``SID``).

Bad credentials are still ``200 "Fails."`` on every version.
"""

from __future__ import annotations

from typing import Any


def login_succeeded(status: int, body: str) -> bool:
    """True if a login response means we're signed in, on any qBittorrent version."""
    return status in (200, 204) and body.strip() in ("Ok.", "")


def session_cookie(cookies: Any) -> dict[str, str] | None:
    """Return ``{name: value}`` for the session cookie, to send back as-is.

    Accepts aiohttp's ``SimpleCookie`` (Morsel values) and httpx's ``Cookies``.
    """
    for name in list(cookies.keys()):
        if name == "SID" or name.startswith("QBT_SID"):
            value = cookies[name]
            return {name: getattr(value, "value", value)}
    return None


def add_succeeded(status: int, body: Any) -> bool:
    """True if ``POST /api/v2/torrents/add`` accepted the torrent.

    Before 5.3 the answer is ``200 "Ok."`` (``"Fails."`` on error). 5.3+ answers
    200 with JSON ``{"success_count", "pending_count", "failure_count", ...}``,
    so a rejected torrent is still HTTP 200.
    """
    if status != 200:
        return False
    if isinstance(body, dict):
        return (body.get("success_count") or 0) + (body.get("pending_count") or 0) > 0
    return str(body).strip() in ("Ok.", "")
