"""Eyemail: its own product now. The account only sends mail through it, so it asks for nothing."""

KEY = "EYEMAIL"
NAME = "Eyemail"

SCOPES = ()
ROUTES = ()
RATE = {"reads_per_minute": 0, "writes_per_minute": 0}
SYNC_TYPES = ()
ON_ACCOUNT_DELETE = "external"

# Where we tell Eyemail that a person's account is gone. The base is the shared Eyemail host.
DELETE_HOOK = {"base": "", "path": "/api/internal/account-deleted", "header": "X-API-Key"}

# What Eyemail may do when it calls us. Nothing here reaches the rest of the account.
PERMISSIONS = (
    "identity:login",      # check an address and password, get a token
    "app:eyemail:read",    # read its own section
    "app:eyemail:write",   # write its own section
)
