# Sankalp and Indo Account

Sankalp is a personal app, like Eyemail and OnDrive. Its chats, history and memory stay in
Sankalp's own store; Indo Account holds the person and one small section per app.

## What is ready on our side

| Piece | Where |
|---|---|
| Rules file | `backend/app/switchboard/personal/sankalp/policy.py` (KEY `SANKALPA`) |
| Its section | `APP_OWNED_FIELDS["SANKALPA"]` |
| Panel card | `APP_DEFAULTS["SANKALPA"]` |
| Return URL | `frontend/shared/apps/sankalp.js` (today `https://sankalp.indoworkspace.in/`) |
| Handoff code | allowed app (`HANDOFF_APPS`) |

## Sign in (the only thing Sankalp needs from us)

Send the person to:

```
https://indoaccount.indoworkspace.in/frontend/login/?next=https://sankalp.indoworkspace.in/&app=SANKALPA
```

After signing in they come back with `?code=...`. Sankalp's **server** swaps it:

```
POST https://zst2ls3svytwsqa7mzg6yeet6a0vxdpy.lambda-url.ap-southeast-2.on.aws/api/v1/internal/token
headers: X-Internal-Key: <the shared secret>, X-Account-Kind: personal
body:    {"code": "...", "client_id": "SANKALPA"}
->  {"access_token", "refresh_token", "token_type": "Bearer", "expires_in": 3600,
     "scope": "profile email", "user_id", "eyemail_id", "full_name"}
```

- the code works once and lives 60 seconds; a wrong or used one answers 400
  `{"detail": "This code is no longer valid."}`
- when the access token is old: `POST /api/v1/internal/token/refresh` with
  `{"refresh_token", "client_id": "SANKALPA"}` (the refresh token is rotated, 30 days)
- check a token: `GET /api/v1/internal/token` with `Authorization: Bearer <token>`

## What Sankalp may read about a person

Only this, and nothing else:

```
GET /api/v1/internal/profile/{address}
headers: X-Internal-Key, X-Account-Kind: personal
-> {"user_id", "eyemail_id", "secondary_email", "created_at", "full_name", "kind"}
```

## Its own section (plan, preferences, connector)

```
GET   /api/v1/internal/apps/sankalpa/{address}
PATCH /api/v1/internal/apps/sankalpa/{address}
DELETE /api/v1/internal/apps/sankalpa/{address}/sessions[/all]
```

Fields Sankalp may write: `status`, `plan`, `planRenewalAt`, `planEndsAt`, `storageUsedBytes`,
`storageLimitBytes`, `preferences`, `connectorLink`, `connectedApps`. Anything else is dropped.

## When a person deletes their Indo Account

The account is marked `pending` first and its data is kept; it is erased only after every app
has said its copy is gone. We call each app's delete hook:

```
POST {SANKALP_BACKEND_URL}/api/v1/internal/account-deleted
headers: Content-Type: application/json, X-API-Key: <the shared secret>
body:    {"eyemail_id": "asha@eyemail.in"}
```

- 2xx (or 404 when there is nothing left) means Sankalp is done - answer only after the data is
  really gone.
- the same call may arrive again: answer the same way (idempotent).
- if the call fails we ask again after 1, 5, 15 and 30 minutes, then hourly, until you answer.

`SANKALP_BACKEND_URL` is the stack parameter `SankalpBackendUrl`. Until it is set the call is
skipped and logged. Say if you need `X-Internal-Key` on this one instead.

## Still to confirm

1. The exact return URL(s) for Sankalp (today only the site root is whitelisted).
2. The Sankalp backend host for the delete hook (`SANKALP_BACKEND_URL`).
3. Which section fields Sankalp will actually write.
