"""The main switchboard: one rules file per app, and the only interpreter of them.

The tree is the map:

    switchboard/
      personal/<app>/policy.py     apps for a person
      business/<app>/policy.py     apps for a company

Every app declares what it may ask for in its own folder, so one app's rules cannot drift into
another's, and a folder that is not finished simply has no KEY and is skipped. This module is the
only place that reads those folders.
"""
from __future__ import annotations

import importlib
import pkgutil
from typing import Any

from . import __name__ as PACKAGE_NAME
from . import __path__ as PACKAGE_PATH

# Every scope an app may ever ask a person for. A file may narrow this; nothing may widen it.
OAUTH_SCOPES = ("profile", "email", "apps")

# The two halves. A request names one; the other is never read for that request.
KINDS = ("personal", "business")


def _read_app(module_name: str, kind: str) -> dict[str, Any] | None:
    module = importlib.import_module(module_name)
    key = getattr(module, "KEY", None)
    if not key:
        # A folder that exists but is not built yet. It is skipped, never guessed at.
        return None
    return {
        "key": key,
        "kind": kind,
        "name": getattr(module, "NAME", key.title()),
        "scopes": tuple(getattr(module, "SCOPES", ())),
        "routes": tuple(getattr(module, "ROUTES", ())),
        "rate": dict(getattr(module, "RATE", {})),
        "sync_types": tuple(getattr(module, "SYNC_TYPES", ())),
        "permissions": tuple(getattr(module, "PERMISSIONS", ())),
        "on_delete": getattr(module, "ON_ACCOUNT_DELETE", "erase"),
        "delete_hook": dict(getattr(module, "DELETE_HOOK", {}) or {}),
        "module": module_name,
    }


def _load() -> dict[str, dict[str, dict[str, Any]]]:
    found: dict[str, dict[str, dict[str, Any]]] = {kind: {} for kind in KINDS}
    for kind in KINDS:
        package = importlib.import_module(f"{PACKAGE_NAME}.{kind}")
        for folder in pkgutil.iter_modules(package.__path__):
            if folder.name.startswith("_"):
                continue
            app = _read_app(f"{PACKAGE_NAME}.{kind}.{folder.name}.policy", kind)
            if app:
                found[kind][app["key"]] = app
    return found


POLICIES = _load()


def policy_for(key: str, kind: str = "personal") -> dict[str, Any]:
    """The rules for one app in one half. Unknown pairs are refused rather than guessed at."""
    wanted = (kind or "personal").strip().lower()
    if wanted not in KINDS:
        raise KeyError(f"No such half: {kind}.")
    try:
        return POLICIES[wanted][key]
    except KeyError:
        raise KeyError(f"No policy is declared for {key} in {wanted}.") from None


def scopes_for(key: str, kind: str = "personal") -> tuple[str, ...]:
    return policy_for(key, kind)["scopes"]


def allows_scope(key: str, scope: str, kind: str = "personal") -> bool:
    return scope in policy_for(key, kind)["scopes"]


def allows_route(key: str, path: str, kind: str = "personal") -> bool:
    for route in policy_for(key, kind)["routes"]:
        if route.endswith("/*") and path.startswith(route[:-1]):
            return True
        if route == path:
            return True
    return False


def allows_sync_type(key: str, sync_type: str, kind: str = "personal") -> bool:
    return sync_type in policy_for(key, kind)["sync_types"]


def summary(kind: str = "personal") -> list[dict[str, Any]]:
    """What the developer screen shows: the rules, without the code behind them."""
    wanted = (kind or "personal").strip().lower()
    return [
        {
            "key": policy["key"],
            "kind": policy["kind"],
            "name": policy["name"],
            "scopes": list(policy["scopes"]),
            "sync_types": list(policy["sync_types"]),
            "permissions": list(policy["permissions"]),
            "on_delete": policy["on_delete"],
        }
        for policy in sorted(POLICIES.get(wanted, {}).values(), key=lambda item: item["key"])
    ]
