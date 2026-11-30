#!/usr/bin/env python3
"""Render docs/assets/console*.svg from synthetic state only.

Usage: PYTHONPATH=src python scripts/console_screenshots.py docs/assets
Needs the tui extra. No real account, board or session data is read.
"""
import asyncio, json, os, sys, tempfile, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

out = Path(sys.argv[1])
tmp = Path(tempfile.mkdtemp())
state = tmp / "state"; state.mkdir(mode=0o700)
os.environ["XDG_STATE_HOME"] = str(state)
root = tmp / "acme-api"; (root / ".git").mkdir(parents=True)
iso = lambda s: (datetime.now(timezone.utc) - timedelta(seconds=s)).isoformat(timespec="seconds")
def board(name, status, parts, **kw):
    d = root / ".firstchair" / "conduct" / name; d.mkdir(parents=True); (d / "lock").touch()
    (d / "board.json").write_text(json.dumps({"schema_version": 1, "name": name, "lead": "claude", "limit": 2, "status": status, "parts": parts, **kw}))
    return d
part = lambda n, seat, mode, st, **kw: {"name": n, "seat": seat, "provider": seat, "mode": mode, "timeout_seconds": 1800.0, "status": st, "exit_code": None, **kw}
live = board("parser-hardening", "running", [
    part("map-errors", "codex", "read", "completed", started_at=iso(900), ended_at=iso(610), usage={"provenance": "measured", "input_tokens": 48210, "output_tokens": 2311}),
    part("second-look", "grok", "read", "completed", started_at=iso(900), ended_at=iso(540)),
    part("fix-parser", "codex", "write", "running", started_at=iso(530), after="map-errors"),
    part("review-fix", "claude", "read", "queued", after="fix-parser"),
], session="s-demo")
board("release-notes", "completed", [
    part("draft", "claude", "read", "completed", started_at=iso(8000), ended_at=iso(7600), usage={"provenance": "measured", "input_tokens": 21000, "output_tokens": 1800}),
    part("check", "codex", "read", "completed", started_at=iso(7600), ended_at=iso(7300), usage={"provenance": "measured", "input_tokens": 20400, "output_tokens": 900}),
])
jobs = root / ".firstchair" / "delegations"
for name, prov, mode, st, started, extra in (
    ("test-gaps", "grok", "read", "running", int(time.time()) - 190, {"pid": os.getpid()}),
    ("cli-docs", "codex", "write", "completed", int(time.time()) - 5400, {"pid": 1, "elapsed_seconds": 412.0, "usage": {"input_tokens": 310000, "output_tokens": 9200}}),
):
    (jobs / name).mkdir(parents=True)
    (jobs / name / "summary.json").write_text(json.dumps({"name": name, "provider": prov, "mode": mode, "status": st, "started_at": started, **extra}))

from firstchair.console import engine
from firstchair.console.app import FirstchairConsole
now = time.time()
acc = lambda key, status, wins, **kw: engine.Account(key, key.split(":")[0], key.partition(":")[2] or None, status, max((w[1] for w in wins), default=None), "provider" if wins else "counted", 40 if wins else None, tuple(engine.UsageWindow(l, p, r) for l, p, r in wins), kw.get("tokens", 0), kw.get("calls", 0), kw.get("cool", 0), kw.get("err"))
accounts = engine.AccountsView((
    acc("claude:work", "ready", [("5h", 34, 9800), ("7d", 52, 302000)], tokens=41000, calls=3),
    acc("claude:personal", "over_budget", [("5h", 93, 2100), ("7d", 61, 250000)]),
    acc("codex", "ready", [("5h", 18, 12000), ("7d", 27, 400000)], tokens=358000, calls=4),
    acc("grok", "ready", [], calls=2),
), 90, False, (), now)
seats = (engine.Seat("codex", True, "0.172.0", "compatible"), engine.Seat("claude", True, "2.1.332", "compatible"), engine.Seat("grok", True, "1.0.77", "verified"))

async def main():
    with mock.patch.object(engine, "accounts", return_value=accounts), mock.patch.object(engine, "seats", return_value=seats), \
         mock.patch.object(engine, "conductor_state", return_value="live"):
        app = FirstchairConsole(root)
        async with app.run_test(size=(104, 44)) as pilot:
            await pilot.pause(3)
            app.save_screenshot(str(out / "console.svg"))
            await pilot.press("s"); await pilot.pause(1)
            app.save_screenshot(str(out / "console-scores.svg"))
asyncio.run(main())

import shutil  # noqa: E402

shutil.rmtree(tmp, ignore_errors=True)
