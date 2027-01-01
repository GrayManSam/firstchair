"""Which provider failures let another seat take over a stage."""

_TRANSIENT_CODES = frozenset({
    "rate_limited",
    "provider_unavailable",
    "provider_timeout",
    # The CLI stopped to ask the user something (consent.py). Another provider
    # or account can take the stage while the user answers it.
    "consent_required",
})

# Failures that belong to one sign-in, not to the provider: a refused or
# revoked login, or a CLI that exited before it answered (Codex exits this
# way when its refresh token was revoked). Another account of the same
# provider may take the stage; another provider may not, so a broken login
# is never hidden behind a different vendor's answer.
_ACCOUNT_CODES = frozenset({
    "authorization_failed",
    "provider_exit",
})


def is_transient(code: str) -> bool:
    """True when another named provider may take over the unfinished stage."""
    return code in _TRANSIENT_CODES


def is_account_failure(code: str) -> bool:
    """True when another account of the same provider may take over the stage."""
    return code in _ACCOUNT_CODES
