# OnDrive and Indo Account

OnDrive is a personal app, like Eyemail. It keeps its files in its own store; Indo Account holds
the person, and one small section per app.

## What exists today

| Piece | Where |
|---|---|
| Rules file | `backend/app/switchboard/personal/ondrive/policy.py` (KEY `ONDRIVE`) |
| Its section | `APP_OWNED_FIELDS["ONDRIVE"]` in `backend/app/repository.py` |
| Panel card | `APP_DEFAULTS["ONDRIVE"]` |
| Return URL | `frontend/shared/apps/ondrive.js` |
| Handoff code | allowed app (`HANDOFF_APPS`) |

## Its own section

Read and write through one route, for every app:

```
GET   /api/v1/internal/apps/ondrive/{address}
PATCH /api/v1/internal/apps/ondrive/{address}
DELETE /api/v1/internal/apps/ondrive/{address}/sessions[/all]
headers: X-Internal-Key, X-Account-Kind: personal
```

Fields OnDrive may write (anything else is dropped):
`status`, `plan`, `planRenewalAt`, `storageUsedBytes`, `storageLimitBytes`, `preferences`,
`connectorLink`, `connectedApps`.

## Sign in

`?next=https://ondrive.indoworkspace.in/&app=ONDRIVE` on
`https://indoaccount.indoworkspace.in/frontend/login/` (or `/signup/`). After sign in the person
lands back with `?code=...`; the server swaps it at `POST /api/v1/internal/token` with
`{"code","client_id":"ONDRIVE"}` and gets `access_token`, `refresh_token`, `expires_in`,
`user_id`, `eyemail_id`.

## Still to confirm with the OnDrive side

1. The exact return URLs (today only `https://ondrive.indoworkspace.in/` is whitelisted).
2. Where Indo Account calls OnDrive when an account is deleted (its `DELETE_HOOK` in the app's policy file).
3. Which of the section fields OnDrive will actually write.
