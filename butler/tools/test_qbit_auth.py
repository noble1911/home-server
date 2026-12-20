"""qBittorrent login/add response handling across versions."""

from http.cookies import SimpleCookie

import httpx

from .qbit_auth import add_is_pending, add_succeeded, login_succeeded, session_cookie


def test_login_old_and_new():
    assert login_succeeded(200, "Ok.")           # <= 5.2
    assert login_succeeded(204, "")              # 5.3+
    assert not login_succeeded(200, "Fails.")    # bad credentials
    assert not login_succeeded(403, "")          # IP banned


def test_session_cookie_aiohttp_and_httpx():
    old = SimpleCookie(); old["SID"] = "abc"
    new = SimpleCookie(); new["QBT_SID_8081"] = "xyz"
    assert session_cookie(old) == {"SID": "abc"}
    assert session_cookie(new) == {"QBT_SID_8081": "xyz"}
    assert session_cookie(httpx.Cookies({"QBT_SID_8081": "xyz"})) == {"QBT_SID_8081": "xyz"}
    assert session_cookie(SimpleCookie()) is None


def test_add_old_and_new():
    assert add_succeeded(200, "Ok.")
    assert add_succeeded(200, {"success_count": 1, "failure_count": 0, "pending_count": 0})
    assert add_succeeded(200, {"success_count": 0, "failure_count": 0, "pending_count": 1})
    assert not add_succeeded(200, {"success_count": 0, "failure_count": 1, "pending_count": 0})
    assert not add_succeeded(200, "Fails.")
    assert not add_succeeded(415, "")
    assert add_succeeded(202, "")                # 5.3: .torrent URL fetched in the background
    assert add_is_pending(202, "")
    assert add_is_pending(200, {"success_count": 0, "pending_count": 1})
    assert not add_is_pending(200, {"success_count": 1, "pending_count": 0})
