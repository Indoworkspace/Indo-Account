"""Telling an app that a person's Indo Account is gone.

One line per app. A new app is one more line here, and nothing else changes: every app that
keeps data of its own is told the moment the account is deleted, so nothing is left behind.

The call carries the address, because the address is the identity. A failed call is logged and
never stops the deletion: the account is already gone and a retry would not find it.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request

logger = logging.getLogger(__name__)

# app key -> where that app listens for "this account is gone".
#   base  the setting that holds the app's own host; "" means the shared Eyemail host
#   path  the route on that host
APP_DELETE_HOOKS: dict[str, dict[str, str]] = {
    "EYEMAIL": {"base": "", "path": "/api/internal/account-deleted"},
    "SANKALPA": {"base": "sankalp", "path": "/api/v1/internal/account-deleted"},
}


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

    def _url_for(self, app: str) -> str:
        hook = APP_DELETE_HOOKS.get(app.upper())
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
        request = urllib.request.Request(
            url,
            data=json.dumps({"eyemail_id": address}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-API-Key": self.secret},
            method="POST",
        )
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
