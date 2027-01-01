"""Telling an app that a person's Indo Account is gone.

Where an app is told lives in the app's own rules file (switchboard/personal/<app>/policy.py,
DELETE_HOOK), so adding an app is one file there and nothing to remember here.

The call carries the address, because the address is the identity. A failed call is logged and
never stops the deletion: the account is already gone and a retry would not find it.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request

from .switchboard import policy as switchboard_policy

logger = logging.getLogger(__name__)


# app key -> where that app listens for "this account is gone".
#   base    the setting that holds the app's own host; "" means the shared Eyemail host
#   path    the route on that host
#   header  the header that carries the shared secret
def _delete_hooks() -> dict[str, dict[str, str]]:
    hooks: dict[str, dict[str, str]] = {}
    for key, policy in switchboard_policy.POLICIES.get("personal", {}).items():
        hook = policy.get("delete_hook") or {}
        if not hook.get("path"):
            continue
        hooks[key] = {
            "base": hook.get("base", ""),
            "path": hook["path"],
            "header": hook.get("header", "X-API-Key"),
        }
    return hooks


APP_DELETE_HOOKS: dict[str, dict[str, str]] = _delete_hooks()


class AppHookSender:
    def __init__(
        self,
        base_url: str,
        *,
        secret: str,
        timeout: float = 6.0,
        app_bases: dict[str, str] | None = None,
    ):
        self.base_url = (base_url or "").rstrip("/")
        self.app_bases = {key: (url or "").rstrip("/") for key, url in (app_bases or {}).items()}
        self.secret = secret
        self.timeout = timeout

    def _hook_for(self, app: str) -> dict[str, str]:
        return APP_DELETE_HOOKS.get(app.upper()) or {}

    def _url_for(self, app: str) -> str:
        hook = self._hook_for(app)
        if not hook:
            return ""
        base = self.app_bases.get(hook["base"], "") if hook["base"] else self.base_url
        if not base:
            return ""
        return f"{base}{hook['path']}"

    def account_deleted(self, address: str, *, app: str = "EYEMAIL") -> bool:
        """Tell the app that this address no longer has an account. True when it was told."""
        url = self._url_for(app)
        if not url:
            logger.warning("Cannot tell %s the account was deleted: no address for it.", app)
            return False
        if not self.secret:
            logger.warning("Cannot tell %s the account was deleted: not configured.", app)
            return False
        header = self._hook_for(app).get("header", "X-API-Key")
        try:
            request = urllib.request.Request(
                url,
                data=json.dumps({"eyemail_id": address}).encode("utf-8"),
                headers={"Content-Type": "application/json", header: self.secret},
                method="POST",
            )
        except ValueError:
            # A host without a scheme (or a malformed one) is a setting mistake, not a crash:
            # say it in the log and let the retry ask again once the setting is fixed.
            logger.exception("Cannot tell %s the account was deleted: bad address %s.", app, url)
            return False
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.status < 300
        except urllib.error.HTTPError as error:
            # 404 means the mailbox was never there, which is the outcome we want.
            if error.code == 404:
                return True
            logger.exception("Could not tell %s about a deleted account.", app)
            return False
        except (urllib.error.URLError, TimeoutError, OSError):
            logger.exception("Could not tell %s about a deleted account.", app)
            return False
