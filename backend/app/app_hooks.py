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

# app key -> the path that app listens on for "this account is gone"
APP_DELETE_HOOKS: dict[str, str] = {
    "EYEMAIL": "/api/internal/account-deleted",
}


class AppHookSender:
    def __init__(self, base_url: str, *, secret: str, timeout: float = 6.0):
        self.base_url = (base_url or "").rstrip("/")
        self.secret = secret
        self.timeout = timeout

    def account_deleted(self, address: str, *, app: str = "EYEMAIL") -> bool:
        """Tell the app that this address no longer has an account. True when it was told."""
        path = APP_DELETE_HOOKS.get(app.upper())
        if not path:
            return False
        if not self.base_url or not self.secret:
            logger.warning("Cannot tell %s the account was deleted: not configured.", app)
            return False
        request = urllib.request.Request(
            f"{self.base_url}{path}",
            data=json.dumps({"eyemail_id": address}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Internal-Key": self.secret},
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
