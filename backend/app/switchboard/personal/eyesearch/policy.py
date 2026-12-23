"""Eyesearch: the search engine. Profile and its own history; no mail, no sync."""

KEY = "EYESEARCH"
NAME = "Eyesearch Search Engine"

SCOPES = ("profile",)
ROUTES = ("/api/v1/app/me", "/api/v1/app/state", "/api/v1/app/history")
RATE = {"reads_per_minute": 120, "writes_per_minute": 30}
SYNC_TYPES = ()
ON_ACCOUNT_DELETE = "erase"
