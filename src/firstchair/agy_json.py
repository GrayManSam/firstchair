"""Parse the JSON result of one Antigravity CLI headless run.

``agy --output-format json`` with the prompt on stdin prints one object:
``status`` (``SUCCESS`` on success), ``response`` (the reply), and ``usage``
with ``input_tokens`` (cache reads included), ``output_tokens`` and
``cache_read_tokens``. The result names no model. It also carries
``conversation_id``: Antigravity saves every headless run as a conversation,
and ``forget_agy_conversation`` deletes that one when the run is over.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Mapping

from .provider import ProviderError
from .strict_json import load_json
from .usage import Reply, Usage
from .versions import check_version

SUPPORTED_VERSION = "1.5.20"
MAX_TOKEN_COUNT = (1 << 63) - 1
CONVERSATION_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def parse_agy_result(output: bytes) -> dict[str, object]:
    try:
        result = load_json(output.decode("utf-8"))
    except (ValueError, RecursionError, UnicodeError):
        raise ProviderError("malformed_response") from None
    if not isinstance(result, dict):
        raise ProviderError("malformed_response")
    return result


# The line Antigravity 1.5.24 writes to stderr when a run is refused, followed by JSON.
ERROR_PREFIX = "AGY_ERROR:"


def agy_failure(stderr: bytes) -> str:
    """A failed run's cause as a code. The provider's message is never kept.

    Seen on 1.5.24, exit code 3: ``AGY_ERROR: {"status":"RESOURCE_EXHAUSTED",
    "error_code":429,...}`` when the account's quota is used up. Only that case
    is recognized; a refused sign-in has not been seen yet and stays ``provider_exit``.
    """
    try:
        text = stderr.decode("utf-8", errors="replace")
    except (AttributeError, ValueError):
        return "provider_exit"
    for line in text.split("\n"):
        line = line.strip()
        if not line.startswith(ERROR_PREFIX):
            continue
        try:
            detail = load_json(line[len(ERROR_PREFIX):].strip())
        except (ValueError, RecursionError):
            continue
        if not isinstance(detail, dict):
            continue
        if detail.get("status") == "RESOURCE_EXHAUSTED" or (
            type(detail.get("error_code")) is int and detail.get("error_code") == 429
        ):
            return "rate_limited"
    return "provider_exit"


def agy_cached_tokens(result: dict[str, object]) -> int | None:
    usage = result.get("usage")
    count = usage.get("cache_read_tokens") if isinstance(usage, dict) else None
    return count if type(count) is int and 0 <= count <= MAX_TOKEN_COUNT else None


def parse_agy_json(output: bytes, *, version: str, returncode: int) -> Reply:
    """Extract a reply from the already bounded stdout of one headless run."""
    check_version("agy", version)
    if returncode != 0:
        raise ProviderError("provider_exit")
    result = parse_agy_result(output)
    status = result.get("status")
    if not isinstance(status, str):
        raise ProviderError("malformed_response")
    if status != "SUCCESS":
        raise ProviderError("provider_turn_failed")
    text = result.get("response")
    if not isinstance(text, str) or not text.strip():
        raise ProviderError("malformed_response")
    usage = Usage()
    reported = result.get("usage")
    if reported is not None:
        if not isinstance(reported, dict):
            raise ProviderError("malformed_response")
        counts = {}
        for field in ("input_tokens", "output_tokens", "cache_read_tokens", "thinking_tokens", "total_tokens"):
            if field in reported:
                count = reported[field]
                if type(count) is not int or not 0 <= count <= MAX_TOKEN_COUNT:
                    raise ProviderError("malformed_response")
                counts[field] = count
        if "input_tokens" in counts and "output_tokens" in counts and (counts["input_tokens"] or counts["output_tokens"]):
            usage = Usage("measured", counts["input_tokens"], counts["output_tokens"])
    return Reply(text, usage)


def agy_conversation_id(output: bytes) -> str | None:
    """The saved conversation a headless run reports, or None."""
    try:
        conversation = parse_agy_result(output).get("conversation_id")
    except ProviderError:
        return None
    if isinstance(conversation, str) and CONVERSATION_ID.fullmatch(conversation):
        return conversation
    return None


def clean_command(executable: str, conversation: str) -> list[str]:
    """Delete exactly one saved conversation. Without an ID, ``clean`` would match every one."""
    if not CONVERSATION_ID.fullmatch(conversation):
        raise ValueError("not a conversation ID")
    return [executable, "conversations", "clean", "--yes", conversation]


def forget_agy_conversation(executable: str, env: Mapping[str, str], output: bytes) -> bool:
    """Delete the conversation this run saved. A failure leaves it in place and is not an error."""
    conversation = agy_conversation_id(output)
    if conversation is None:
        return False
    try:
        result = subprocess.run(
            clean_command(executable, conversation), env=dict(env), stdin=subprocess.DEVNULL,
            capture_output=True, timeout=30, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0
