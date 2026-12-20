#!/usr/bin/env python3
"""Tell MyAnonamouse the server's current IP (its "dynamic seedbox" call).

The mam_id session Prowlarr uses is tied to the home connection; if the ISP
changes our IP, MAM stops accepting it ("mam_id expired or invalid") and book
searches silently lose MAM. This reads the current mam_id from Prowlarr's
MyAnonamouse indexer, calls MAM's dynamicSeedbox endpoint, and, if MAM hands
back a rotated mam_id, saves it into Prowlarr so the two never drift apart.

The MAM session must be created with "Allow session to set dynamic seedbox"
ticked (Preferences -> Security). MAM rate-limits this to once an hour.
Runs daily and at login via launchd (scripts/19-host-maintenance.sh).
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime
from http.cookies import SimpleCookie
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PROWLARR = os.environ.get("MAM_PROWLARR_URL", "http://localhost:9696")
MAM_URL = "https://t.myanonamouse.net/json/dynamicSeedbox.php"
LOG = Path.home() / "Library/Logs/mam-dynamic-ip.log"


def log(msg: str) -> None:
    line = f"{datetime.now().isoformat(timespec='seconds')} {msg}"
    print(line)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as f:
        f.write(line + "\n")


def env_value(name: str) -> str:
    v = os.environ.get(name)
    if v:
        return v
    for line in (REPO / "butler/.env").read_text().splitlines():
        if line.startswith(name + "="):
            return line.split("=", 1)[1].strip().strip("'\"")
    sys.exit(f"{name} not set and not in butler/.env")


def prowlarr(path: str, key: str, method: str = "GET", body=None):
    req = urllib.request.Request(PROWLARR + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"X-Api-Key": key, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        raw = r.read()
    return json.loads(raw) if raw else None


def main() -> int:
    key = env_value("PROWLARR_API_KEY")
    idx = next((i for i in prowlarr("/api/v1/indexer", key)
                if "myanonamouse" in f"{i.get('definitionName')}{i.get('implementation')}{i['name']}".lower()), None)
    if not idx:
        log("no MyAnonamouse indexer in Prowlarr; nothing to do")
        return 0
    field = next(f for f in idx["fields"] if f["name"] == "mamId")
    mam_id = (field.get("value") or "").strip()
    if not mam_id:
        log("MyAnonamouse indexer has no mam_id set")
        return 1

    req = urllib.request.Request(MAM_URL, headers={"Cookie": f"mam_id={mam_id}", "User-Agent": "homeserver-dynamic-ip"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            status, body, headers = r.status, r.read().decode(errors="replace"), r.headers
    except urllib.error.HTTPError as e:
        status, body, headers = e.code, e.read().decode(errors="replace"), e.headers

    try:
        msg = json.loads(body).get("msg", body)
    except ValueError:
        msg = body[:200]

    # MAM may rotate the session cookie: keep Prowlarr on the latest one.
    new_id = None
    for raw in headers.get_all("Set-Cookie") or []:
        c = SimpleCookie(); c.load(raw)
        if "mam_id" in c and c["mam_id"].value and c["mam_id"].value != mam_id:
            new_id = c["mam_id"].value
    if new_id:
        field["value"] = new_id
        prowlarr(f"/api/v1/indexer/{idx['id']}", key, "PUT", idx)
        log("MAM rotated the mam_id; saved the new one to Prowlarr")

    if status == 200:
        log(f"ok: {msg}")  # "Completed" (IP updated) or "No change"
        return 0
    if status == 429:
        log(f"rate limited (one change an hour): {msg}")
        return 0
    log(f"FAILED HTTP {status}: {msg}. If the session expired, create a new one at MAM "
        "Preferences -> Security (ASN lock, 'Allow session to set dynamic seedbox') and paste it into Prowlarr.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
