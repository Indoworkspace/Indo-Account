"""Sankalp: the workspace app. Reads the person's name and language, keeps its own history."""

KEY = "SANKALPA"
NAME = "Sankalp"

SCOPES = ("profile",)
ROUTES = ("/api/v1/app/me", "/api/v1/app/state", "/api/v1/app/history")
RATE = {"reads_per_minute": 120, "writes_per_minute": 30}
SYNC_TYPES = ()
ON_ACCOUNT_DELETE = "erase"

# Where we tell Sankalp that a person's account is gone. Its host comes from the stack.
DELETE_HOOK = {"base": "sankalp", "path": "/api/v1/internal/account-deleted", "header": "X-API-Key"}
