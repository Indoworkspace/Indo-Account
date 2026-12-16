"""Eyebrowse: the browser. Keeps bookmarks, tabs and history in step, and nothing else."""

KEY = "EYEBROWSE"
NAME = "Eyebrowse Browser"

# What the app may ask a person for.
SCOPES = ("profile", "email")

# Routes this app may call, beyond the shared ones every signed-in app gets.
ROUTES = (
    "/api/v1/app/me",
    "/api/v1/app/state",
    "/api/v1/app/sync/*",
)

# How hard it may push, per account.
RATE = {"reads_per_minute": 120, "writes_per_minute": 30}

# Data the app stores through sync, and what happens to it when the account goes.
SYNC_TYPES = ("bookmarks", "tabs", "history", "logins", "settings", "pinned")
ON_ACCOUNT_DELETE = "erase"
