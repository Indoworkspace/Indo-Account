# Indo Account

Two halves, and nothing shared between them except the API contract in `docs/`.

```
frontend/     the pages. GitHub Pages serves this through the small redirects at the root.
  index.html        the landing page: sends you to the panel or to sign in
  login/            sign in
  signup/           create an account
  forgot/           password reset
  management/       the panel: personal info, security, notifications, privacy,
                    account actions, connected apps
  shared/           browser modules the pages import (api-client, session-store, store)
  assets/           images and icons
  scripts/          the relative-path checker run by npm run check
  styles.css

backend/      the API. One Lambda, one deploy.
  app/main.py         HTTP routes
  app/repository.py   DynamoDB access, the only place that touches the table
  app/security.py     hashing, tokens, OTP codes
  app/emailer.py      the bridge to Eyemail's send-mail
  app/switchboard/    the main brain: one rules file per app, plus policy.py which reads them
  app/developer/      the outside world's side of "Sign in with Indo Account"
  tests/              the offline suite: 147 checks

docs/         the contracts other teams build against
```

## The two files at the root

GitHub Pages serves the repository root, and the pages live in `frontend/`. Rather than a folder per
page, there are two files:

- `index.html` - forwards `/Indo-Account/` to `frontend/`.
- `404.html` - Pages serves this for any path that is not a real file, so `/login/`, `/signup/`,
  `/forgot/` and `/management/...` are forwarded into `frontend/` with the query string and hash
  kept.

That means the root holds no page folders at all, and a short link still works.

Both stop being necessary the day Pages is switched to `GitHub Actions` with
`.github/workflows/pages.yml`, which publishes `frontend/` directly.

## Checks

```
npm run check                     # node --check over every page script, plus relative paths
python3 backend/tests/app_data_smoke.py   # 147 checks against a fake DynamoDB
```
