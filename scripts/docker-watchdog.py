#!/usr/bin/env python3
"""Restart OrbStack if its Docker VM has frozen.

On 2026-12-01 and 2026-12-20 the OrbStack VM hung (OrbStack's own log:
"sampling stacks due to VM hang", disk health checks timing out). Containers
kept "running" but nothing answered: the Cloudflare tunnel, Butler, Jellyfin
requests, everything, until someone noticed and restarted OrbStack by hand.

launchd runs this every 2 minutes (scripts/19-host-maintenance.sh). If
`docker info` fails FAILS_BEFORE_RESTART times in a row (~6 minutes), it saves
OrbStack's logs for diagnosis and restarts OrbStack. At most one restart per
MIN_GAP, so a VM that won't come back isn't restarted in a loop.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path

FAILS_BEFORE_RESTART = 3
MIN_GAP = 30 * 60
LOGDIR = Path.home() / "Library/Logs/docker-watchdog"
STATE = LOGDIR / "state.json"
ORB_LOGS = Path.home() / ".orbstack/log"
PATH = "/usr/local/bin:/opt/homebrew/bin:" + str(Path.home() / ".orbstack/bin") + ":/usr/bin:/bin:/usr/sbin:/sbin"


def log(msg: str) -> None:
    LOGDIR.mkdir(parents=True, exist_ok=True)
    with (LOGDIR / "watchdog.log").open("a") as f:
        f.write(f"{datetime.now().isoformat(timespec='seconds')} {msg}\n")


def run(cmd: list[str], timeout: int) -> tuple[bool, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env={"PATH": PATH, "HOME": str(Path.home())})
        return p.returncode == 0, (p.stdout + p.stderr).strip()
    except subprocess.TimeoutExpired:
        return False, f"timed out after {timeout}s"
    except OSError as e:
        return False, str(e)


def load() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {"fails": 0, "last_restart": 0}


def save(state: dict) -> None:
    LOGDIR.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state))


def save_diagnostics() -> Path:
    d = LOGDIR / datetime.now().strftime("%Y%m%d-%H%M%S")
    d.mkdir(parents=True, exist_ok=True)
    for name in ("vmgr.log", "vmgr.1.log", "vmgr.sample.log", "gui.log"):
        src = ORB_LOGS / name
        if src.exists():
            shutil.copy2(src, d / name)
    for name, cmd in (("vm_stat.txt", ["vm_stat"]), ("ps.txt", ["ps", "-Ao", "pid,pcpu,rss,etime,comm", "-r"]),
                      ("swap.txt", ["sysctl", "vm.swapusage"])):
        _, out = run(cmd, 20)
        (d / name).write_text(out)
    return d


def main() -> None:
    state = load()
    ok, out = run(["docker", "info", "--format", "{{.ServerVersion}}"], 30)
    if ok:
        if state["fails"]:
            log(f"docker responding again after {state['fails']} failed check(s)")
        state["fails"] = 0
        save(state)
        return

    state["fails"] += 1
    log(f"docker not responding ({state['fails']}/{FAILS_BEFORE_RESTART}): {out[:200]}")
    if state["fails"] < FAILS_BEFORE_RESTART:
        save(state)
        return
    if time.time() - state["last_restart"] < MIN_GAP:
        log("restarted less than 30 min ago; not restarting again (needs a person)")
        save(state)
        return

    diag = save_diagnostics()
    log(f"restarting OrbStack; diagnostics saved to {diag}")
    stopped, out = run(["orbctl", "stop"], 120)
    if not stopped:
        log(f"orbctl stop failed ({out[:120]}); killing OrbStack")
        run(["pkill", "-9", "-f", "OrbStack"], 20)
        time.sleep(5)
    started, out = run(["orbctl", "start"], 300)
    state.update(fails=0, last_restart=time.time())
    save(state)
    ok, _ = run(["docker", "info", "--format", "{{.ServerVersion}}"], 60)
    log(f"OrbStack restart {'succeeded, docker responding' if ok else 'done but docker still not responding: ' + out[:120]}")


if __name__ == "__main__":
    main()
