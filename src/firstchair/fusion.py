"""GitHub Copilot Fusion: Copilot's server-side multi-model router, picked with ``--model fusion``.

From the Copilot CLI changelog and the installed 1.0.117's own help:

- 1.0.104: "Managed model "fusion" now starts sessions on Auto and applies
  fusionTier settings".
- 1.0.106: "Shell completion for --model suggests the fusion alias" and "Add a
  Fusion tier setting to `copilot config`". ``copilot help config`` on 1.0.117:
  "The CLI and SDK accept `fusion` as the model name; stored model IDs remain
  `auto`", and ``fusionTier`` is "standard", "high" or "max", "Set with
  `copilot config fusionTier <tier>`; a managed organization setting may
  override it".
- 1.0.124: ``--fusion-tier`` / ``--auto-tier`` choose a tier "in ACP mode".

``COPILOT_AUTO_TIER`` is not the Fusion tier: it sets the Auto *routing
profile* ("efficiency", "balance" or "intelligence"). In prompt mode
(``-p``) on 1.0.117 the only official way to choose standard, high or max is
the persisted ``fusionTier`` setting. Firstchair never changes the user's
Copilot settings, so a requested tier is checked against that setting before
a worker starts, and a mismatch refuses the run with the command to fix it.
"""

from __future__ import annotations

import shutil
import subprocess

from .provider import ProviderError
from .versions import read_version

MODEL = "fusion"
TIERS = ("standard", "high", "max")
# The fusion alias for --model and the fusionTier setting both arrived in 1.0.106.
MIN_VERSION = (1, 0, 106)
# Names Copilot may report for the router itself rather than a model it routed to.
ROUTER_NAMES = frozenset({"auto", "fusion"})


class FusionError(ValueError):
    """A Fusion option Firstchair refuses, with a message for the user."""


def is_fusion(model: str | None) -> bool:
    return model is not None and (model.lower() == MODEL or model.lower().startswith(MODEL + ":"))


def check_tier(tier: str) -> str:
    value = tier.strip().lower()
    if value not in TIERS:
        raise FusionError(f"unknown Copilot Fusion tier {tier!r}; choose {', '.join(TIERS)}")
    return value


def resolve(provider: str, model: str | None, tier: str | None) -> tuple[str | None, str | None]:
    """The model to pass and the Fusion tier asked for, from ``--model`` and ``--fusion-tier``.

    ``fusion:high`` is shorthand for ``--model fusion --fusion-tier high``. A
    tier alone implies ``--model fusion``. Fusion belongs to Copilot only.
    """
    shorthand = None
    if is_fusion(model):
        assert model is not None
        _, colon, rest = model.partition(":")
        shorthand = check_tier(rest) if colon else None
    if tier is not None:
        tier = check_tier(tier)
        if shorthand is not None and shorthand != tier:
            raise FusionError(f"--model {model} and --fusion-tier {tier} name different Fusion tiers")
        if model is not None and not is_fusion(model):
            raise FusionError(f"--fusion-tier needs --model fusion, not --model {model}")
    wanted = tier or shorthand
    if not (is_fusion(model) or wanted):
        return model, None
    if provider != "copilot":
        raise FusionError(
            "Copilot Fusion (--model fusion, fusion:TIER or --fusion-tier) is a GitHub Copilot "
            f"option; the {provider} worker cannot use it"
        )
    return MODEL, wanted


def preflight(env: dict[str, str], tier: str | None, *, timeout: float = 10.0) -> str | None:
    """Check the installed Copilot can run Fusion; return the configured tier, if any.

    Fails closed: a Copilot older than 1.0.106, an unreadable version, or a
    requested tier that the sign-in's ``fusionTier`` setting does not name
    refuses the run before a worker starts. Only ``copilot --version`` and
    ``copilot config fusionTier`` run; both read local state and send no prompt.
    """
    executable = shutil.which("copilot", path=env.get("PATH"))
    if executable is None:
        raise FusionError("copilot is not on PATH")
    try:
        result = subprocess.run(
            [executable, "--version"], capture_output=True, text=True, timeout=timeout, env=env, check=True,
        )
        version = read_version("copilot", result.stdout)
    except (OSError, subprocess.SubprocessError, ProviderError):
        raise FusionError("could not read the Copilot CLI version, so Copilot Fusion is refused") from None
    if tuple(int(part) for part in version.split(".")) < MIN_VERSION:
        raise FusionError(
            f"Copilot Fusion needs Copilot CLI {'.'.join(map(str, MIN_VERSION))} or later; "
            f"this is {version}"
        )
    configured = configured_tier(executable, env, timeout=timeout)
    if tier is not None and configured != tier:
        now = f"is {configured!r}" if configured else "is not set"
        home = " (with this account's COPILOT_HOME)" if env.get("COPILOT_HOME") else ""
        raise FusionError(
            f"Copilot Fusion tier {tier!r} was asked for, but this sign-in's fusionTier setting {now}. "
            "Copilot takes the tier only from that setting outside ACP mode, and Firstchair does not "
            f"change your Copilot settings. Run `copilot config fusionTier {tier}`{home} and try again"
        )
    return configured


def configured_tier(executable: str, env: dict[str, str], *, timeout: float = 10.0) -> str | None:
    """The ``fusionTier`` setting, or None when it is unset or unreadable.

    ``copilot config KEY`` prints the value, or exits 1 when the key is unset.
    """
    try:
        result = subprocess.run(
            [executable, "config", "fusionTier"], capture_output=True, text=True,
            timeout=timeout, env=env, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    value = result.stdout.strip().lower() if result.returncode == 0 else ""
    return value if value in TIERS else None


def label(tier: str | None) -> str:
    return f"{MODEL}:{tier}" if tier else MODEL


def recorded_models(
    tier: str | None, reply_model: str | None, usage_models: list[str],
) -> tuple[str, list[str]]:
    """The model a Fusion run used, and every model it reported, never a guess.

    Copilot's usage file lists tokens per model, and the reply event names its
    model. Names of the router itself (``auto``, ``fusion``) are not models.
    When Copilot names no routed model, the run records ``fusion:<tier>``.
    """
    routed = [name for name in usage_models if name.lower() not in ROUTER_NAMES]
    if reply_model and reply_model.lower() not in ROUTER_NAMES and reply_model not in routed:
        routed.append(reply_model)
    return (routed[0] if routed else label(tier)), routed
