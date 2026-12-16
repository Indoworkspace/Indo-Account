"""Eyemail: its own product now. The account only sends mail through it, so it asks for nothing."""

KEY = "EYEMAIL"
NAME = "Eyemail"

SCOPES = ()
ROUTES = ()
RATE = {"reads_per_minute": 0, "writes_per_minute": 0}
SYNC_TYPES = ()
ON_ACCOUNT_DELETE = "external"
