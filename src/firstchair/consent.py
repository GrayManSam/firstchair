"""Recognize a CLI stopping to ask for the user's consent, so Firstchair never answers for them.

Claude Code 2.1.340 asks before it continues a session under a different
account than the one that started it ("Continue this session as …",
"Continuing this conversation in a new account shares its history …",
"Continue, and don't ask again for …", "Change login"). Other CLIs may add
the same kind of question, or a terms screen, at any time.

Firstchair runs CLIs where nobody can answer: workers, stages and usage
probes. When one of them stops on such a screen, the run fails with the code
``consent_required``. Firstchair never agrees for the user. The account rests
(rotation moves on to another one), and the message tells the user to open
the CLI in a terminal once and answer it there.

Only a CLI's own screens and error output are checked, never a model's reply,
and the phrases are the dialog's own wording, so ordinary text doesn't match.

GitHub Copilot CLI asks a different question when an account hits a rate
limit: "Switch to Copilot Fusion mode?" ("Switch to auto mode?" in remote
sessions), quoted from ``copilot help limits`` on 1.0.117 and the 1.0.108
changelog. Yes would move the session onto other models, billed per model on
the user's plan. Firstchair never answers it either. Because the account is
out of usage, it is reported as ``rate_limited`` (``code`` below), not as a
consent question: the account rests, rotation or a fallback takes the stage,
and there is nothing for the user to answer in a terminal.
"""

from __future__ import annotations

import re

CODE = "consent_required"

# Lowercase. Each one names a question only the person can answer.
PHRASES = (
    # Claude Code 2.1.340: a session started under another account.
    "continue this session as",
    "continuing this conversation in a new account",
    "you won't be asked again about sessions started as",
    "continue, and don't ask again for",
    # Wording other CLIs use for the same kinds of question.
    "agree and continue",
    "accept and continue",
    "i agree to the terms",
    "accept the updated terms",
    "review and accept the terms",
    "you must accept the terms",
    "consent to continue",
    "requires your consent",
    "switch accounts to continue",
    "started with a different account",
    "started under a different account",
    "belongs to a different account",
    "signed in as a different account",
)

# Lowercase. Copilot CLI's rate-limit question (copilot help limits, 1.0.108+).
# Also matches the rate-limit errors that name the same mode (1.0.109).
RATE_LIMIT_SWITCH = (
    "switch to copilot fusion mode",
    "switch to auto mode",
)
RATE_LIMIT_CODE = "rate_limited"

_SPACE = re.compile(r"\s+")


def _flat(text: str | bytes) -> str:
    if isinstance(text, bytes):
        text = text.decode("utf-8", errors="replace")
    # Screens wrap and pad; compare with single spaces and straight quotes.
    return _SPACE.sub(" ", text.lower()).replace("’", "'")


def detect(text: str | bytes | None) -> str | None:
    """The phrase that shows a consent question in text, or None."""
    if not text:
        return None
    flat = _flat(text)
    return next((phrase for phrase in PHRASES if phrase in flat), None)


def detect_switch(text: str | bytes | None) -> str | None:
    """The phrase that shows Copilot's rate-limit "Switch to Copilot Fusion mode?" question, or None."""
    if not text:
        return None
    flat = _flat(text)
    return next((phrase for phrase in RATE_LIMIT_SWITCH if phrase in flat), None)


def code(text: str | bytes | None) -> str | None:
    """The failure code for a question a CLI stopped on, or None.

    Copilot's switch-to-Fusion question is ``rate_limited``; every other
    question here is ``consent_required``. Neither is ever answered.
    """
    if detect_switch(text):
        return RATE_LIMIT_CODE
    return CODE if detect(text) else None


def advice(provider: str) -> str:
    return (f"{provider} stopped to ask for your consent (an account or terms question) and "
            f"Firstchair never answers it for you. Open {provider} in a terminal on that sign-in once, "
            "answer it, and run the work again")
