"""Parse the JSONL stream of one GitHub Copilot CLI prompt-mode run.

``copilot -p ... --output-format json`` prints one JSON object per line. The
reply is the ``content`` of the last ``assistant.message`` event that asks
for no more tools, the model is that event's ``model``, and a final
``result`` event carries the exit code. Token counts are not in the stream:
``--usage-output-file`` writes them, per model, when the session ends.
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Mapping
from pathlib import Path

from .provider import ProviderError
from .strict_json import load_json
from .usage import Reply, Usage
from .versions import check_version

SUPPORTED_VERSION = "1.0.117"
MAX_TOKEN_COUNT = (1 << 63) - 1
MODEL_NAME_LIMIT = 128


def _events(output: bytes) -> list[dict[str, object]]:
    try:
        events = [load_json(line) for line in output.decode("utf-8").split("\n") if line.strip()]
    except (ValueError, RecursionError, UnicodeError):
        raise ProviderError("malformed_response") from None
    if not events or not all(isinstance(event, dict) and isinstance(event.get("type"), str) for event in events):
        raise ProviderError("malformed_response")
    return events  # type: ignore[return-value]


def parse_usage_file(raw: bytes | None) -> tuple[Usage, int | None]:
    """Input and output tokens summed over every model, and the cached input among them.

    Copilot's ``inputTokens`` already includes cache reads and writes. A missing
    or malformed file is unknown usage, never a failed reply.
    """
    if not raw:
        return Usage(), None
    try:
        report = load_json(raw.decode("utf-8"))
    except (ValueError, RecursionError, UnicodeError):
        return Usage(), None
    metrics = report.get("modelMetrics") if isinstance(report, dict) else None
    if not isinstance(metrics, dict) or not metrics:
        return Usage(), None
    totals = {"inputTokens": 0, "outputTokens": 0, "cacheReadTokens": 0}
    for entry in metrics.values():
        usage = entry.get("usage") if isinstance(entry, dict) else None
        if not isinstance(usage, dict):
            return Usage(), None
        for field in totals:
            count = usage.get(field, 0)
            if type(count) is not int or not 0 <= count <= MAX_TOKEN_COUNT:
                return Usage(), None
            totals[field] += count
    if not (totals["inputTokens"] or totals["outputTokens"]):
        return Usage(), None
    return Usage("measured", totals["inputTokens"], totals["outputTokens"]), totals["cacheReadTokens"]


def _consent(output: bytes) -> str | None:
    """consent_required when an error event says Copilot stopped to ask the user something."""
    from . import consent

    for line in output.decode("utf-8", errors="replace").split("\n"):
        if '"error"' in line and consent.detect(line):
            return consent.CODE
    return None


def parse_copilot_jsonl(
    output: bytes, *, version: str, returncode: int, usage_file: bytes | None = None,
) -> Reply:
    """Extract the reply from the already bounded stdout of one prompt-mode run."""
    check_version("copilot", version)
    if returncode != 0:
        raise ProviderError(_consent(output) or "provider_exit")
    events = _events(output)
    if any(event["type"] in {"error", "session.error"} for event in events):
        raise ProviderError(_consent(output) or "provider_turn_failed")
    results = [event for event in events if event["type"] == "result"]
    if len(results) != 1 or results[0] is not events[-1]:
        raise ProviderError("malformed_response")
    if results[0].get("exitCode") != 0:
        raise ProviderError("provider_turn_failed")
    final = None
    for event in events:
        if event["type"] != "assistant.message":
            continue
        data = event.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("content"), str):
            raise ProviderError("malformed_response")
        requests = data.get("toolRequests", [])
        if not isinstance(requests, list):
            raise ProviderError("malformed_response")
        if not requests:
            final = data
    if final is None or not str(final["content"]).strip():
        raise ProviderError("malformed_response")
    model = final.get("model")
    if not isinstance(model, str) or not model or len(model) > MODEL_NAME_LIMIT:
        model = None
    usage, _ = parse_usage_file(usage_file)
    return Reply(str(final["content"]), usage, model=model)


def forget_sessions(env: Mapping[str, str], folder: str, *, empty_only: bool) -> int:
    """Remove the sessions Copilot saved for one folder Firstchair owns. Returns how many.

    Copilot keeps each session in ``$COPILOT_HOME/session-state/<id>/`` and has
    no command to delete one. Only a session whose ``workspace.yaml`` names
    exactly ``folder`` is removed. With ``empty_only``, only one whose events
    are all session bookkeeping (``session.*``) goes, so no conversation is lost.
    Callers pass only folders Firstchair made: a worker's worktree, a temporary
    folder, or the usage probe's folder, never a person's own project.
    """
    home = Path(env.get("COPILOT_HOME") or Path(env.get("HOME", str(Path.home()))) / ".copilot")
    sessions = home / "session-state"
    if not sessions.is_dir() or sessions.is_symlink():
        return 0
    wanted = {f"cwd: {spelling}" for spelling in {folder, os.path.realpath(folder)}}
    removed = 0
    for session in sessions.iterdir():
        try:
            if session.is_symlink() or not session.is_dir():
                continue
            lines = (session / "workspace.yaml").read_text(encoding="utf-8").splitlines()
            if not wanted & {line.strip() for line in lines}:
                continue
            if empty_only:
                log = session / "events.jsonl"
                events = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
                if not all(str(json.loads(line).get("type", "")).startswith("session.")
                           for line in events if line.strip()):
                    continue
            shutil.rmtree(session, ignore_errors=True)
            removed += 1
        except (OSError, ValueError, AttributeError):
            continue
    return removed
