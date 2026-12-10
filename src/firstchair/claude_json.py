"""Parse the Claude Code headless text result envelope."""

import json
import re
import time
from dataclasses import replace

from . import consent
from .provider import ProviderError
from .quota import parse_claude_stream
from .strict_json import load_json
from .usage import Reply, parse_usage
from .versions import check_version

SUPPORTED_VERSION = "2.1.328"
ERROR_SUBTYPES = (
    "error_during_execution",
    "error_max_budget_usd",
    "error_max_structured_output_retries",
    "error_max_turns",
)


# The API status Claude Code reports with a failed result, as a code. 429 is out
# of usage; 529 (overloaded) and 503 pass on their own, so another seat takes the
# stage instead of the run failing.
API_STATUS_CODES = {
    429: "rate_limited",
    401: "authorization_failed",
    403: "authorization_failed",
    503: "provider_unavailable",
    529: "provider_unavailable",
}


def status_code(status: object) -> str | None:
    return API_STATUS_CODES.get(status) if type(status) is int else None


def parse_claude_json(output: bytes, *, version: str, returncode: int) -> Reply:
    """Extract a reply from the already bounded stdout of one JSON-mode run."""
    check_version("claude", version)
    invalid_result = "provider_exit" if returncode != 0 else "malformed_response"
    try:
        result = load_json(output.decode("utf-8"))
    except (ValueError, RecursionError):
        raise ProviderError(invalid_result) from None
    if not isinstance(result, dict) or result.get("type") != "result":
        raise ProviderError(invalid_result)

    if result.get("is_error") is True:
        if consent.detect(str(result.get("result") or "")):
            raise ProviderError(consent.CODE)
        code = status_code(result.get("api_error_status"))
        if code is not None:
            raise ProviderError(code)
    if returncode != 0:
        raise ProviderError("provider_exit")

    subtype = result.get("subtype")
    is_error = result.get("is_error")
    if is_error is True or subtype in ERROR_SUBTYPES:
        raise ProviderError("provider_turn_failed")
    if subtype != "success" or is_error is not False:
        raise ProviderError("malformed_response")
    if result.get("api_error_status") is not None or result.get("errors"):
        raise ProviderError("provider_turn_failed")

    text = result.get("result")
    if not isinstance(text, str) or not text.strip():
        raise ProviderError("malformed_response")
    return Reply(text, parse_usage(result), model=main_model(result))


MODEL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/\[\]-]{0,127}$")


def main_model(result: dict[str, object]) -> str | None:
    """The model that wrote most of the output, from the envelope's ``modelUsage``.

    Claude Code can spend a few tokens on a small model beside the main one,
    so the model with the most output tokens did the work. Anything malformed
    reads as no model, never as a failed reply.
    """
    usage = result.get("modelUsage")
    if not isinstance(usage, dict) or not usage:
        return None
    best, most = None, -1
    for name, counts in usage.items():
        if not isinstance(name, str) or not MODEL_NAME.fullmatch(name) or not isinstance(counts, dict):
            return None
        output = counts.get("outputTokens")
        if type(output) is not int or output < 0:
            return None
        if output > most:
            best, most = name, output
    return best


def parse_claude_stream_reply(output: bytes, *, version: str, returncode: int) -> Reply:
    """Extract a reply from one ``stream-json`` run.

    The last ``result`` line is the same envelope JSON mode prints, and it is
    held to the same rules. A ``rate_limit_event`` in the stream adds the
    account's real usage. Output with no result line is judged as a whole,
    so a single JSON-mode envelope is still accepted.
    """
    envelope = output
    for line in reversed(output.splitlines()):
        try:
            message = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(message, dict) and message.get("type") == "result":
            envelope = line
            break
    reply = parse_claude_json(envelope, version=version, returncode=returncode)
    try:
        return replace(reply, quota=parse_claude_stream(output, time.time()))
    except ValueError:
        return reply
