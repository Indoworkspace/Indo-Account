"""OnDrive: the drive product. Its files live in its own store, so it asks for nothing here."""

KEY = "ONDRIVE"
NAME = "OnDrive"

SCOPES = ()
ROUTES = ()
RATE = {"reads_per_minute": 0, "writes_per_minute": 0}
SYNC_TYPES = ()
ON_ACCOUNT_DELETE = "external"

# OnDrive has no delete hook yet: the app's folder leaves this out until its URL is known.

# What OnDrive may do when it calls us. Nothing here reaches the rest of the account.
PERMISSIONS = (
    "identity:login",      # check an address and password, get a token
    "app:ondrive:read",    # read its own section
    "app:ondrive:write",   # write its own section
)
