"""The developer side of "Sign in with Indo Account".

Someone outside our four apps registers a client, gets redirect URIs on record, and can be shown
what they are allowed to ask for. The rules they must live inside are the switchboard's, not
theirs: this package can only read them.
"""
from __future__ import annotations

from typing import Any

from ..switchboard import policy as app_policy


def catalogue() -> list[dict[str, Any]]:
    """What every app may ask for, for the developer screen. Read-only."""
    return app_policy.summary()


def allowed_scopes(client_id: str) -> tuple[str, ...]:
    """The scopes this client may request, from its own switchboard file.

    Unknown clients get nothing rather than a default, so a typo cannot widen a scope.
    """
    try:
        return app_policy.scopes_for(client_id.upper())
    except KeyError:
        return ()


def check_registration(redirect_uris: list[str], scopes: list[str]) -> list[str]:
    """Return the problems with a proposed registration. Empty means it is acceptable."""
    problems: list[str] = []
    for uri in redirect_uris:
        if not uri.startswith("https://") and not uri.startswith("http://localhost"):
            problems.append(f"redirect URI must be https, or http://localhost: {uri}")
    for scope in scopes:
        if scope not in app_policy.OAUTH_SCOPES:
            problems.append(f"unknown scope: {scope}")
    if not redirect_uris:
        problems.append("at least one redirect URI is required")
    return problems
