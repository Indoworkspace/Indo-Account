"""The main switchboard: one rules file per app, and the only interpreter of them.

Every app - ours today, anyone else's later - declares what it may ask for in its own file. This
module is the only place that reads those files, so the rules cannot drift apart: one file decides
one app, and a broken file cannot reach into another app's behaviour.
"""
from __future__ import annotations

import importlib
import pkgutil
from typing import Any

from . import __name__ as PACKAGE_NAME
from . import __path__ as PACKAGE_PATH

# Every scope an app may ever ask a person for. A file may narrow this; nothing may widen it.
OAUTH_SCOPES = ("profile", "email", "apps")


def _load() -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for module_info in pkgutil.iter_modules(PACKAGE_PATH):
        if module_info.name.startswith("_") or module_info.name == "policy":
            continue
        module = importlib.import_module(f"{PACKAGE_NAME}.{module_info.name}")
        key = getattr(module, "KEY", None)
        if not key:
            continue
        found[key] = {
            "key": key,
            "name": getattr(module, "NAME", key.title()),
            "scopes": tuple(getattr(module, "SCOPES", ())),
            "routes": tuple(getattr(module, "ROUTES", ())),
            "rate": dict(getattr(module, "RATE", {})),
            "sync_types": tuple(getattr(module, "SYNC_TYPES", ())),
            "on_delete": getattr(module, "ON_ACCOUNT_DELETE", "erase"),
            "module": module_info.name,
        }
    return found


POLICIES = _load()


def policy_for(key: str) -> dict[str, Any]:
    """The rules for one app. Unknown keys are refused rather than guessed at."""
    try:
        return POLICIES[key]
    except KeyError:
        raise KeyError(f"No policy is declared for {key}.") from None


def scopes_for(key: str) -> tuple[str, ...]:
    return policy_for(key)["scopes"]


def allows_scope(key: str, scope: str) -> bool:
    return scope in policy_for(key)["scopes"]


def allows_route(key: str, path: str) -> bool:
    for route in policy_for(key)["routes"]:
        if route.endswith("/*") and path.startswith(route[:-1]):
            return True
        if route == path:
            return True
    return False


def allows_sync_type(key: str, kind: str) -> bool:
    return kind in policy_for(key)["sync_types"]


def summary() -> list[dict[str, Any]]:
    """What the developer screen shows: the rules, without the code behind them."""
    return [
        {
            "key": policy["key"],
            "name": policy["name"],
            "scopes": list(policy["scopes"]),
            "sync_types": list(policy["sync_types"]),
            "on_delete": policy["on_delete"],
        }
        for policy in sorted(POLICIES.values(), key=lambda item: item["key"])
    ]
