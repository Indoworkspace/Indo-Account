"""Eyemail, business side. A company's mail, on the company's own domain.

Not set up yet. The folder exists so the shape is decided now: when this file gains a KEY, the
reader picks it up and nothing else has to change. Until then it is skipped, and a business
request for Eyemail answers that the business side is not open yet.
"""

# KEY is deliberately absent: the switchboard ignores this file until the business side is built.
# KEY = "EYEMAIL"
NAME = "Eyemail for Business"

SCOPES = ("profile", "email")
ROUTES = ("/api/v1/internal/apps/eyemail/*",)
RATE = {"reads_per_minute": 120, "writes_per_minute": 60}
SYNC_TYPES = ()
ON_ACCOUNT_DELETE = "external"

# What the business section will hold once it is built, so the field list is on record:
#   plan            - the company's pool, not a person's
#   storageUsedBytes / storageLimitBytes - the pool, shared by the company
#   seats           - how many addresses the company has
#   domain          - the company's own domain
#   connectorLink / connectedApps - the same shape as the personal side
