#!/usr/bin/env python3
"""Move kids' films from Movies into the Kids Movies library.

Jellyfin libraries are folder-based, so "Kids Movies" is its own folder on each
drive. A film moves when, in Radarr, it:
  * is tagged ``kids`` (force), or
  * has genres Animation AND Family and a child rating (G / PG / U / TV-Y...),
and is NOT tagged ``not-kids`` (override), has a file, and isn't downloading.

The folder is renamed on the Mac (same drive, so instant) rather than moved by
Radarr: inside Radarr's container the two folders are separate bind mounts, so
Radarr would copy and delete instead. Radarr is then given the new path
(moveFiles=false) and rescanned, and Jellyfin rescans its libraries.

Must run as a process with Full Disk Access (macOS blocks /Volumes otherwise):
launchd runs it with host-agent's Python (scripts/19-host-maintenance.sh).

    kids-movies.py --dry-run     # list what would move
    kids-movies.py               # move
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
RADARR = os.environ.get("KIDS_RADARR_URL", "http://localhost:7878")
JELLYFIN = os.environ.get("KIDS_JELLYFIN_URL", "http://localhost:8096")
LOG = Path(os.environ.get("KIDS_MOVIES_LOG", Path.home() / "Library/Logs/kids-movies.log"))

# Radarr root folder (container path) -> (kids root folder in Radarr, host source dir, host kids dir)
ROOTS = {
    "/data/Media/Movies": ("/data/Media/Kids Movies", "/Volumes/HomeServer/Media/Movies", "/Volumes/HomeServer/Media/Kids Movies"),
    "/movies-hs2": ("/kids-movies-hs2", "/Volumes/HomeServer2/Media/Movies", "/Volumes/HomeServer2/Media/Kids Movies"),
}
KIDS_CERTS = {"G", "PG", "U", "TV-Y", "TV-Y7", "TV-G", "TV-PG"}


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


def call(base: str, path: str, headers: dict, method: str = "GET", body=None, timeout: int = 60):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={**headers, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    return json.loads(raw) if raw else None


def is_kids(movie: dict, tags: dict[int, str]) -> tuple[bool, str]:
    names = {tags.get(t, "") for t in movie.get("tags", [])}
    if "not-kids" in names:
        return False, "tagged not-kids"
    if "kids" in names:
        return True, "tagged kids"
    genres = set(movie.get("genres") or [])
    cert = (movie.get("certification") or "").upper()
    if {"Animation", "Family"} <= genres and cert in KIDS_CERTS:
        return True, f"Animation+Family, {cert}"
    return False, ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    rh = {"X-Api-Key": env_value("RADARR_API_KEY")}
    jh = {"Authorization": f'MediaBrowser Token="{env_value("JELLYFIN_API_KEY")}"'}

    tags = {t["id"]: t["label"].lower() for t in call(RADARR, "/api/v3/tag", rh)}
    queued = {q.get("movieId") for q in call(RADARR, "/api/v3/queue?pageSize=1000", rh).get("records", [])}
    movies = call(RADARR, "/api/v3/movie", rh)

    todo = []
    for m in movies:
        root = (m.get("rootFolderPath") or "").rstrip("/")
        if root not in ROOTS or not m.get("hasFile") or m["id"] in queued:
            continue
        ok, why = is_kids(m, tags)
        if ok:
            todo.append((m, root, why))

    if not todo:
        log("nothing to move")
        return 0
    if args.dry_run:
        for m, root, why in todo:
            print(f"would move: {m['title']} ({m.get('year')}) [{why}]  {m['path']}")
        print(f"{len(todo)} film(s)")
        return 0

    moved, failed = 0, 0
    for m, root, why in todo:
        kids_root, host_src_root, host_kids_root = ROOTS[root]
        folder = Path(m["path"]).name
        src, dst = Path(host_src_root) / folder, Path(host_kids_root) / folder
        try:
            Path(host_kids_root).mkdir(parents=True, exist_ok=True)
            if dst.exists():
                raise RuntimeError(f"{dst} already exists")
            if not src.is_dir():
                raise RuntimeError(f"{src} not found")
            os.rename(src, dst)  # same drive: instant
        except Exception as e:
            log(f"FAILED {m['title']} ({m.get('year')}): {e}")
            failed += 1
            continue
        try:
            # Set the exact path (the bulk editor would rebuild the folder name
            # from Radarr's naming rules, which may not match the folder on disk).
            m["path"] = f"{kids_root}/{folder}"
            m["rootFolderPath"] = kids_root
            call(RADARR, f"/api/v3/movie/{m['id']}?moveFiles=false", rh, "PUT", m)
        except Exception as e:  # put it back so Radarr and disk agree
            os.rename(dst, src)
            log(f"FAILED {m['title']}: Radarr update failed ({e}); folder moved back")
            failed += 1
            continue
        moved += 1
        log(f"moved {m['title']} ({m.get('year')}) [{why}] -> {dst}")

    if moved:
        ids = [m["id"] for m, *_ in todo]
        call(RADARR, "/api/v3/command", rh, "POST", {"name": "RescanMovie", "movieIds": ids})
        time.sleep(2)
        try:
            call(JELLYFIN, "/Library/Refresh", jh, "POST")
        except Exception as e:
            log(f"Jellyfin refresh failed: {e}")
    log(f"done: {moved} moved, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
