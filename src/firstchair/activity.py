"""What this computer sent through each Codex, Grok and Copilot account, from their own session logs.

Read only, and only counts: no prompt or reply text is kept.

- Codex writes ``sessions/YYYY/MM/DD/rollout-*.jsonl`` in its home. A
  ``token_count`` event carries the session's running token totals, so each
  call is the step between two totals. ``task_started`` marks a prompt and
  ``turn_context`` names the model.
- Copilot writes ``session-state/<id>/events.jsonl``: ``user.message`` is a
  prompt, ``assistant.message`` carries ``outputTokens``.
- Grok keeps ``sessions/<folder>/prompt_history.jsonl``: prompts only, with no
  token counts.

A session in a named profile's own home belongs to that profile. One in the
provider's default home belongs to whichever profile the switch engine saw
as the default at that moment (its timeline), or to "default" before the
engine first looked.

Files are read incrementally: the reader keeps each file's offset and reads
only what was appended since.
"""

from __future__ import annotations

import contextlib
import datetime
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

PROVIDERS = ("codex", "grok", "copilot")
LAST_KEPT = 6
_MAX_LINE = 4 * 1024 * 1024


@dataclass
class Record:
    at: float
    kind: str  # "prompt" or "call"
    sent: int = 0
    recv: int = 0
    model: str | None = None


@dataclass
class _File:
    offset: int = 0
    inode: int = 0
    records: list[Record] = field(default_factory=list)
    totals: tuple[int, int] = (0, 0)  # Codex: the last running totals (input, output).
    model: str | None = None


def _stamp(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) / (1000.0 if value > 1e11 else 1.0)
    if not isinstance(value, str):
        return None
    with contextlib.suppress(ValueError):
        text = value.replace("Z", "+00:00")
        # Python before 3.11 can't read nanoseconds; trim to microseconds.
        if "." in text:
            head, _, tail = text.partition(".")
            digits = "".join(ch for ch in tail if ch.isdigit())
            zone = tail[len(digits):]
            text = f"{head}.{digits[:6]}{zone}"
        return datetime.datetime.fromisoformat(text).timestamp()
    return None


def _int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def parse_codex(line: dict, state: _File) -> Record | None:
    at = _stamp(line.get("timestamp"))
    payload = line.get("payload")
    if at is None or not isinstance(payload, dict):
        return None
    kind = line.get("type")
    if kind == "turn_context" and isinstance(payload.get("model"), str):
        state.model = payload["model"]
        return None
    if kind != "event_msg":
        return None
    if payload.get("type") == "task_started":
        return Record(at, "prompt", model=state.model)
    if payload.get("type") != "token_count":
        return None
    info = payload.get("info")
    totals = info.get("total_token_usage") if isinstance(info, dict) else None
    if not isinstance(totals, dict):
        return None
    sent, recv = _int(totals.get("input_tokens")), _int(totals.get("output_tokens"))
    before = state.totals
    state.totals = (sent, recv)
    if (sent, recv) == before:
        return None  # The same totals again, sent with fresh rate limits.
    if sent < before[0] or recv < before[1]:
        before = (0, 0)  # A new session in the same file starts over.
    return Record(at, "call", sent - before[0], recv - before[1], state.model)


def parse_copilot(line: dict, state: _File) -> Record | None:
    at = _stamp(line.get("timestamp"))
    data = line.get("data")
    if at is None or not isinstance(data, dict):
        return None
    kind = line.get("type")
    if kind == "session.model_change" and isinstance(data.get("newModel"), str):
        state.model = data["newModel"]
    if kind == "user.message":
        return Record(at, "prompt", model=state.model)
    if kind == "assistant.message":
        return Record(at, "call", 0, _int(data.get("outputTokens")), state.model)
    return None


def parse_grok(line: dict, state: _File) -> Record | None:
    at = _stamp(line.get("timestamp"))
    if at is None or line.get("is_bash") is True:
        return None
    return Record(at, "prompt")


PARSERS = {"codex": parse_codex, "copilot": parse_copilot, "grok": parse_grok}


def session_files(provider: str, home: Path, since: float) -> list[Path]:
    """The provider's session logs under home changed since ``since``."""
    found: list[Path] = []
    if provider == "codex":
        # Day folders: only those that can hold a file changed since then.
        day = datetime.date.fromtimestamp(since) - datetime.timedelta(days=1)
        candidates = []
        while day <= datetime.date.today():
            candidates.append(home / "sessions" / f"{day:%Y}" / f"{day:%m}" / f"{day:%d}")
            day += datetime.timedelta(days=1)
        roots = candidates
        pattern = "rollout-*.jsonl"
    elif provider == "copilot":
        roots, pattern = [home / "session-state"], "*/events.jsonl"
    else:
        roots, pattern = [home / "sessions"], "*/prompt_history.jsonl"
    for root in roots:
        if not root.is_dir():
            continue
        for path in root.glob(pattern):
            with contextlib.suppress(OSError):
                if path.stat().st_mtime >= since and path.is_file() and not path.is_symlink():
                    found.append(path)
    return sorted(found)


class ActivityReader:
    """Keeps each file's offset between polls, so a poll reads only new lines."""

    def __init__(self) -> None:
        self.files: dict[Path, _File] = {}

    def read_file(self, provider: str, path: Path) -> list[Record]:
        state = self.files.setdefault(path, _File())
        try:
            info = path.stat()
        except OSError:
            return state.records
        if info.st_ino != state.inode or info.st_size < state.offset:
            state.offset, state.records, state.totals, state.model = 0, [], (0, 0), None
            state.inode = info.st_ino
        if info.st_size == state.offset:
            return state.records
        parse = PARSERS[provider]
        try:
            with path.open("rb") as handle:
                handle.seek(state.offset)
                while True:
                    raw = handle.readline(_MAX_LINE)
                    if not raw.endswith(b"\n"):
                        break  # Being written: read it next time.
                    state.offset += len(raw)
                    try:
                        line = json.loads(raw)
                    except (ValueError, RecursionError):
                        continue
                    if isinstance(line, dict) and (record := parse(line, state)) is not None:
                        state.records.append(record)
        except OSError:
            pass
        return state.records

    def records(self, provider: str, homes: dict[str | None, Path], since: float) -> list[tuple[str | None, Record]]:
        """Every record since ``since``: (profile, record). profile None is the default home."""
        found: list[tuple[str | None, Record]] = []
        for profile, home in homes.items():
            for path in session_files(provider, home, since):
                for record in self.read_file(provider, path):
                    if record.at >= since:
                        found.append((profile, record))
        # Forget files left behind, so a long-running engine doesn't grow.
        live = {path for profile, home in homes.items() for path in session_files(provider, home, since)}
        for path in [p for p in self.files if p not in live and _belongs(p, homes)]:
            del self.files[path]
        return found

    def summary(self, timeline: dict[str, list[list[object]]], now: float,
                homes: dict[str, dict[str | None, Path]] | None = None) -> dict[str, object]:
        midnight = datetime.datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        since = min(midnight, now - 3600.0)
        homes = homes if homes is not None else provider_homes()
        result: dict[str, object] = {}
        for provider in PROVIDERS:
            places = homes.get(provider) or {}
            rows = self.records(provider, places, since)
            line = timeline.get(provider) or []
            attributed = [(profile or _owner(line, record.at), record) for profile, record in rows]
            result[provider] = summarize(attributed, now, midnight)
        return result


def _belongs(path: Path, homes: dict[str | None, Path]) -> bool:
    return any(home in path.parents for home in homes.values())


def _owner(line: list[list[object]], at: float) -> str:
    owner = "default"
    for moment, profile in line:
        if isinstance(moment, (int, float)) and moment <= at:
            owner = profile if isinstance(profile, str) else "default"
        else:
            break
    return owner


def summarize(rows: list[tuple[str, Record]], now: float, midnight: float) -> dict[str, object]:
    """Per account: sent, received and prompts in the last hour and today, and the newest prompts."""
    windows: dict[str, dict[str, list[int]]] = {"hour": {}, "today": {}}
    for profile, record in rows:
        for name, start in (("hour", now - 3600.0), ("today", midnight)):
            if record.at >= start:
                counts = windows[name].setdefault(profile, [0, 0, 0])
                counts[0] += record.sent
                counts[1] += record.recv
                counts[2] += record.kind == "prompt"
    # The newest prompts: each prompt and the calls after it, until the next prompt.
    groups: list[dict[str, object]] = []
    for profile, record in sorted(rows, key=lambda item: item[1].at):
        if record.kind == "prompt" or not groups or groups[-1]["profile"] != profile:
            groups.append({"at": record.at, "profile": profile, "model": record.model,
                           "calls": 0, "sent": 0, "recv": 0})
        group = groups[-1]
        if record.kind == "call":
            group["calls"] = int(group["calls"]) + 1  # type: ignore[call-overload]
            group["sent"] = int(group["sent"]) + record.sent  # type: ignore[call-overload]
            group["recv"] = int(group["recv"]) + record.recv  # type: ignore[call-overload]
            group["model"] = record.model or group["model"]
    return {"hour": windows["hour"], "today": windows["today"], "last": groups[-LAST_KEPT:][::-1]}


def provider_homes() -> dict[str, dict[str | None, Path]]:
    """The default home of each provider (None) and every named profile's home."""
    from .accounts import HOME_VARIABLE, SWITCHABLE, list_profiles, profile_home

    homes: dict[str, dict[str | None, Path]] = {}
    for provider in PROVIDERS:
        value = os.environ.get(HOME_VARIABLE[provider])
        homes[provider] = {None: Path(value) if value and os.path.isabs(value) else Path.home() / SWITCHABLE[provider]}
    with contextlib.suppress(OSError, ValueError):
        for item in list_profiles(include_cswap=False):
            if item["provider"] in homes:
                homes[item["provider"]][item["profile"]] = profile_home(item["provider"], item["profile"])
    return homes

