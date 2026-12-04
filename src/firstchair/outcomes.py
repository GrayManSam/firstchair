"""The outcome ledger: what each worker run produced, and how the lead judged it.

Every finished delegate job and conductor part appends one ``outcome`` event
to ``.firstchair/ledger/outcomes.jsonl`` in the project's main checkout.
Later events add what the lead learned afterwards: a ``verdict`` (accepted,
revised or rejected), test results and confirmed review findings. Events
carry counts, names and versions only. Task text, replies, diffs and file
paths never enter the ledger.

``summarize`` turns the ledger into a report by provider, model, effort and
kind of work. ``route`` uses the same evidence to pick an ``auto`` seat.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import statistics
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

try:
    import fcntl
except ImportError:  # No POSIX file locks on this platform.
    fcntl = None  # type: ignore[assignment]

SCHEMA_VERSION = 1
KINDS = ("design", "implement", "fix", "test", "review", "research", "docs")
VERDICTS = ("accepted", "revised", "rejected")
SOURCES = ("work", "bench", "grade", "trial")
# Set to 1 for runs that check Firstchair itself rather than do work. Their
# outcomes are filed as ``trial``: kept, but never counted as evidence.
TRIAL_ENV = "FIRSTCHAIR_TRIAL"
# The sources a lead may move a past run between. Bench and grade runs keep theirs.
RECLASSIFIABLE = ("work", "trial")
# Failures where the provider refused the run (out of usage, signed out). They say
# nothing about how well the provider works, so the report counts them apart.
REFUSALS = ("rate_limited", "authorization_failed")
# Who judged a run, strongest first. A stronger judge's verdict stands over a
# weaker one whatever the order: the lead's own word beats what Firstchair
# read from a merge, which beats a reviewer's verdict, which beats a grader's.
JUDGES = ("lead", "merge", "review", "grade")
# Filed for the record only: a review by the same provider whose work it checked.
SELF_REVIEW = "self-review"
TEST_RESULTS = ("pass", "fail")
# Fewer judged runs than this and a group is "too few to compare".
MIN_RUNS = 5
# The share of auto parts that go to a less measured candidate, once evidence exists.
EXPLORE_RATE = 0.10
# Reading stops here, so a runaway ledger cannot exhaust memory.
MAX_LEDGER_BYTES = 64 * 1024 * 1024
RUN_ID = re.compile(r"^[0-9a-f]{32}$")
Z_95 = 1.959963984540054


def ledger_file(state: Path) -> Path:
    """The ledger under a project's ``.firstchair`` directory."""
    return state / "ledger" / "outcomes.jsonl"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def check_kind(kind: object) -> str | None:
    if kind is None:
        return None
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    return str(kind)


def append(state: Path, event: dict[str, object]) -> None:
    """Add one event as one line, under a lock so parallel parts never interleave."""
    path = ledger_file(state)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    marker = state / ".gitignore"
    if not marker.exists():
        marker.write_text("*\n", encoding="utf-8")
    line = json.dumps({"schema_version": SCHEMA_VERSION, **event}, sort_keys=True) + "\n"
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(descriptor, "a", encoding="utf-8") as stream:
        if fcntl is not None:
            fcntl.flock(stream, fcntl.LOCK_EX)
        stream.write(line)


def read(state: Path) -> list[dict[str, object]]:
    """Every readable event. A torn or foreign line is skipped, not fatal."""
    path = ledger_file(state)
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_LEDGER_BYTES)
    except FileNotFoundError:
        return []
    events = []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        with contextlib.suppress(ValueError, RecursionError):
            event = json.loads(line)
            if isinstance(event, dict) and event.get("schema_version") == SCHEMA_VERSION:
                events.append(event)
    return events


def runs(events: list[dict[str, object]]) -> list[dict[str, object]]:
    """Outcomes with every later event folded in, oldest first.

    A later verdict, test result or findings count replaces an earlier one,
    so the lead can correct a verdict by giving it again. A ``source`` event
    moves a run between everyday work and trials, so a run recorded before
    anyone said it was a trial can be set aside without rewriting the ledger.
    """
    by_id: dict[str, dict[str, object]] = {}
    order: list[str] = []
    for event in events:
        run_id = event.get("run_id")
        if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
            continue
        kind = event.get("event")
        if kind == "outcome" and run_id not in by_id:
            by_id[run_id] = dict(event)
            order.append(run_id)
        elif kind == "source" and run_id in by_id:
            if event.get("source") in RECLASSIFIABLE and by_id[run_id].get("source", "work") in RECLASSIFIABLE:
                by_id[run_id]["source"] = event["source"]
        elif kind == "check" and run_id in by_id:
            if event.get("tests") in TEST_RESULTS:
                by_id[run_id]["tests"] = event["tests"]
        elif kind == "verdict" and run_id in by_id:
            run = by_id[run_id]
            judge = event.get("by", "lead")
            if judge == SELF_REVIEW and event.get("verdict") in VERDICTS:
                run["self_review"] = event["verdict"]  # Shown, never counted as a verdict.
            if judge not in JUDGES:
                continue
            current = run.get("verdict_by")
            if current in JUDGES and JUDGES.index(judge) > JUDGES.index(str(current)):
                # A weaker judge does not replace a stronger one, but tests still count.
                if "tests" in event:
                    run["tests"] = event["tests"]
                continue
            for field in ("verdict", "tests", "findings"):
                if field in event:
                    run[field] = event[field]
            if "verdict" in event:
                run["verdict_by"] = judge
    for run in by_id.values():
        reworked = run.get("builds_on_run")
        if isinstance(reworked, str) and reworked in by_id:
            by_id[reworked]["reworked"] = True
    return [by_id[run_id] for run_id in order]


def latest_run(events: list[dict[str, object]], name: str) -> dict[str, object] | None:
    """The most recent outcome recorded under a job or part name."""
    found = None
    for run in runs(events):
        if run.get("name") == name:
            found = run
    return found


def wilson(successes: int, total: int) -> tuple[float, float] | None:
    """The 95% Wilson score interval for a rate, or None with no runs."""
    if total <= 0:
        return None
    rate = successes / total
    denominator = 1 + Z_95**2 / total
    centre = rate + Z_95**2 / (2 * total)
    spread = Z_95 * math.sqrt(rate * (1 - rate) / total + Z_95**2 / (4 * total**2))
    return max(0.0, (centre - spread) / denominator), min(1.0, (centre + spread) / denominator)


def model_label(run: dict[str, object]) -> str:
    """The model a run is counted under: the one used when known, else the one asked for."""
    for field in ("model_used", "model_requested"):
        value = run.get(field)
        if isinstance(value, str) and value:
            return value
    return "default"


def cli_line(version: object) -> str:
    """A CLI's major.minor release line. Evidence is compared within one line."""
    if not isinstance(version, str):
        return "unknown"
    parts = version.split(".")
    return ".".join(parts[:2]) if len(parts) >= 2 else "unknown"


def _median(values: list[float]) -> float | None:
    return round(statistics.median(values), 1) if values else None


def _rate(count: int, total: int) -> dict[str, object] | None:
    interval = wilson(count, total)
    if interval is None:
        return None
    return {"rate": round(count / total, 3), "low": round(interval[0], 3), "high": round(interval[1], 3)}


def _numbers(members: list[dict[str, object]], field: str) -> list[float]:
    """The field's numeric values. A bool is not a number here."""
    values = []
    for run in members:
        value = run.get(field)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            values.append(float(value))
    return values


def summarize(
    events: list[dict[str, object]], *, kind: str | None = None, since: str | None = None,
    source: str = "work",
) -> dict[str, object]:
    """Group runs by provider, model, effort and kind, with sample sizes and intervals."""
    groups: dict[tuple[str, str, str, str], list[dict[str, object]]] = defaultdict(list)
    for run in runs(events):
        if source != "all" and run.get("source", "work") != source:
            continue
        if kind is not None and run.get("kind") != kind:
            continue
        if since is not None and str(run.get("at", "")) < since:
            continue
        key = (
            str(run.get("provider")), model_label(run), str(run.get("effort") or "default"),
            str(run.get("kind") or "unspecified"),
        )
        groups[key].append(run)
    rows = []
    for (provider, model, effort, group_kind), everyone in sorted(groups.items()):
        members = [run for run in everyone if run.get("failure") not in REFUSALS]
        completed = sum(1 for run in members if run.get("status") == "completed")
        judged = [run for run in members if run.get("verdict") in VERDICTS]
        accepted = sum(1 for run in judged if run["verdict"] == "accepted")
        revised = sum(1 for run in judged if run["verdict"] == "revised")
        tested = [run for run in members if run.get("tests") in TEST_RESULTS]
        passed = sum(1 for run in tested if run["tests"] == "pass")
        wall = _numbers(members, "wall_seconds")
        tokens = _numbers(members, "total_tokens")
        scoped = [count for count in _numbers(members, "out_of_scope")]
        rows.append({
            "provider": provider, "model": model, "effort": effort, "kind": group_kind,
            "runs": len(members),
            "refused": len(everyone) - len(members),
            "completed": _rate(completed, len(members)),
            "judged": len(judged),
            "accepted": _rate(accepted, len(judged)),
            "revised": _rate(revised, len(judged)),
            "rejected": len(judged) - accepted - revised,
            "judged_by": {
                judge: sum(1 for run in judged if run.get("verdict_by", "lead") == judge)
                for judge in JUDGES
            },
            "self_reviewed": sum(1 for run in members if "self_review" in run),
            "tested": len(tested),
            "tests_passed": _rate(passed, len(tested)),
            "reworked": sum(1 for run in members if run.get("reworked")),
            "out_of_scope_runs": sum(1 for count in scoped if count > 0),
            "median_wall_seconds": _median(wall),
            "median_total_tokens": _median(tokens),
            "comparable": len(judged) >= MIN_RUNS,
            "cli_lines": sorted({cli_line(run.get("cli_version")) for run in members}),
        })
    return {
        "source": source, "kind": kind, "since": since, "min_runs": MIN_RUNS, "groups": rows,
        "note": (
            "rates are out of judged runs; groups under min_runs judged runs are too few to compare"
        ),
    }


def _evidence(
    events: list[dict[str, object]], provider: str, mode: str, kind: str | None, line: str,
) -> tuple[int, int]:
    """Judged and accepted ``auto``-style runs of one provider on its current CLI line and model.

    Only runs without a requested model count, because an ``auto`` seat asks for
    none. When the provider reports the model it used, only runs on the most
    recent such model count, so a new default model starts with no evidence.
    """
    candidates = [
        run for run in runs(events)
        if run.get("provider") == provider and run.get("mode") == mode
        and not run.get("model_requested") and cli_line(run.get("cli_version")) == line
        and (kind is None or run.get("kind") == kind)
        and run.get("source", "work") == "work"
    ]
    used = [run.get("model_used") for run in candidates if isinstance(run.get("model_used"), str)]
    if used:
        current = used[-1]
        candidates = [run for run in candidates if run.get("model_used") in {current, None}]
    judged = [run for run in candidates if run.get("verdict") in VERDICTS]
    return len(judged), sum(1 for run in judged if run["verdict"] == "accepted")


def _draw(name: str | None) -> float:
    """A number in [0, 1) from a part name and today's UTC date.

    A plan and a run of the same name on the same day pick alike, and a name
    used every day does not explore always or never. A job with no name draws at random.
    """
    if name is None:
        return int.from_bytes(os.urandom(4), "big") / 2**32
    key = f"{name}|{datetime.now(timezone.utc).date().isoformat()}"
    return int(hashlib.sha256(key.encode("utf-8")).hexdigest()[:8], 16) / 2**32


def route(
    order: list[str], events: list[dict[str, object]], *, mode: str, kind: str | None,
    lines: dict[str, str], name: str | None, explore: bool = True,
) -> tuple[str, dict[str, object]]:
    """Pick from ``order``, the installed candidates in the static order.

    Static order until some candidate has ``MIN_RUNS`` judged runs. Then the
    best lower bound of the acceptance interval wins among measured
    candidates, ties going to the static order. ``EXPLORE_RATE`` of parts go
    to the least measured other candidate so new models get measured.
    """
    if not order:
        raise ValueError("no candidates")
    table = []
    for provider in order:
        judged, accepted = _evidence(events, provider, mode, kind, lines.get(provider, "unknown"))
        interval = wilson(accepted, judged)
        table.append({
            "provider": provider, "judged": judged, "accepted": accepted,
            "low": None if interval is None else round(interval[0], 3),
        })
    reason: dict[str, object] = {"kind": kind, "candidates": table}
    measured = [row for row in table if row["judged"] >= MIN_RUNS]
    if len(order) == 1 or not measured:
        return order[0], {**reason, "rule": "static"}
    best = max(measured, key=lambda row: (row["low"], -order.index(row["provider"])))
    others = [row for row in table if row is not best]
    if explore and others and _draw(name) < EXPLORE_RATE:
        pick = min(others, key=lambda row: (row["judged"], order.index(row["provider"])))
        return str(pick["provider"]), {**reason, "rule": "explore"}
    return str(best["provider"]), {**reason, "rule": "evidence"}


# The last lines a review or grade must end with, as the presets ask for them.
_VERDICT_LINE = re.compile(r"^\W*verdict\W*:\W*(clean|changes needed)\W*$", re.IGNORECASE)
_FINDINGS_LINE = re.compile(r"^\W*findings\W*:\W*([0-9]{1,4})\W*$", re.IGNORECASE)
_GRADE_LINE = re.compile(r"^\W*grade\W*:\W*(accepted|revised|rejected)\W*$", re.IGNORECASE)


def _last_match(pattern: re.Pattern[str], text: str, window: int) -> str | None:
    """The pattern's group from the last ``window`` non-blank lines, latest first."""
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
    for line in reversed(lines[-window:]):
        match = pattern.match(line)
        if match:
            return match.group(1).lower()
    return None


def review_verdict(reply: str) -> tuple[str | None, int | None]:
    """What a review reply says of the work it checked: a verdict and a findings count.

    ``Verdict: clean`` is accepted and ``Verdict: changes needed`` is revised.
    The verdict counts only as the reply's last line, so a verdict quoted or
    taken back earlier in the reply does not decide it.
    """
    said = _last_match(_VERDICT_LINE, reply, 1)
    verdict = {"clean": "accepted", "changes needed": "revised"}.get(said or "")
    findings = _last_match(_FINDINGS_LINE, reply, 3) if verdict else None
    return verdict, None if findings is None else int(findings)


def grade_verdict(reply: str) -> str | None:
    """A grader's grade, only from the reply's last line."""
    return _last_match(_GRADE_LINE, reply, 1)
