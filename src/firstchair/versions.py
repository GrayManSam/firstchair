"""Version gates for the provider output contracts."""

import re
from typing import Literal

from .provider import ProviderError

VERIFIED = {
    "codex": ("0.170.0", "0.171.0"),
    "claude": ("2.1.328", "2.1.329"),
    "grok": ("1.0.77",),
    "copilot": ("1.0.117",),
    "agy": ("1.5.20",),
}
COMPATIBLE = {
    "codex": ((0, 170, 0), (0, 180, 0)),
    "claude": ((2, 1, 328), (2, 2, 0)),
    "grok": ((1, 0, 77), (1, 1, 0)),
    "copilot": ((1, 0, 117), (1, 1, 0)),
    "agy": ((1, 5, 20), (1, 6, 0)),
}

# Contracts a seat may run under.
Contract = Literal["verified", "compatible"]
SUPPORTED_CONTRACTS: tuple[Contract, ...] = ("verified", "compatible")
# The ProviderError codes a version check can end in.
VersionError = Literal["provider_unavailable", "unsupported_provider_version"]
VERSION_ERRORS: tuple[VersionError, ...] = ("provider_unavailable", "unsupported_provider_version")
# What one probe of a CLI reports: a contract, no CLI at all, or why the check failed.
ProbeContract = Contract | Literal["missing"] | VersionError

VERSION = re.compile(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}")
VERSION_CANDIDATE = re.compile(r"(?:^|[\s(\[])([0-9]+(?:\.[0-9]+){2}[^\s()\[\]]*)")


def read_version(provider: str, output: str) -> str:
    # Copilot ends its version line with a full stop: "GitHub Copilot CLI 1.0.117."
    candidates = [match.group(1).rstrip(".") for match in VERSION_CANDIDATE.finditer(output)]
    if provider not in VERIFIED or len(candidates) != 1 or not VERSION.fullmatch(candidates[0]):
        raise ProviderError("unsupported_provider_version")
    return candidates[0]


def supported_range(provider: str) -> str:
    """The versions the gate accepts, as ``>=LOW, <HIGH``."""
    low, high = COMPATIBLE[provider]
    return f">={'.'.join(map(str, low))}, <{'.'.join(map(str, high))}"


def support_note(provider: str, version: str | None) -> str:
    """What was found against what is accepted, for doctor and run alike."""
    found = version if version is not None else "no readable version"
    return f"found {found}; supported {supported_range(provider)}"


def check_version(provider: str, version: str) -> Contract:
    if provider not in VERIFIED or not VERSION.fullmatch(version):
        raise ProviderError("unsupported_provider_version")
    if version in VERIFIED[provider]:
        return "verified"
    try:
        parts = tuple(int(part) for part in version.split("."))
    except ValueError:
        raise ProviderError("unsupported_provider_version") from None
    low, high = COMPATIBLE[provider]
    if low <= parts < high:
        return "compatible"
    raise ProviderError("unsupported_provider_version")


def version_error(error: ProviderError) -> VersionError:
    """The code of a failed version check. Any other failure is not ours to name."""
    code = str(error)
    for known in VERSION_ERRORS:
        if code == known:
            return known
    raise error
