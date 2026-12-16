# Sign in with Indo Account

For an app that is not ours. The person never types an Indo password into your app; they sign in
here, see exactly what you are asking for, and your app receives a token.

Base URL: `https://ig4s3omb7uwdfsl64u7fhw3ta0ahxnb.lambda-url.ap-southeast-2.on.aws`

---

## 0. Getting registered

There is no self-service signup yet. We register a client by hand:

```
cd backend
python3 register_oauth_client.py --client-id eyebrowse --name "Eyebrowse" \
    --redirect-uri https://eyebrowse.example/callback --scopes profile,email
```

You get a `client_id`. There is no client secret: this is a public client, and the PKCE exchange
below is what keeps the code safe.

Scopes:

| Scope | Gives you |
|---|---|
| `profile` | user_id, full_name, nickname, language |
| `email` | the person's `@eyemail.in` address |
| `apps` | which Indo apps they have connected |

Ask for the smallest set you need. You cannot ask for a scope we did not register for you.

## 1. Send the person to us

Build a verifier, keep it, and send them to our sign-in page with the challenge:

```
verifier  = 43-128 random characters, kept on your server or in the app
challenge = base64url(sha256(verifier)) without padding

https://indoworkspace.github.io/Indo-Account/Sign%20in/index.html
    ?client_id=eyebrowse
    &redirect_uri=https://eyebrowse.example/callback
    &scope=profile%20email
    &code_challenge=<challenge>
```

After they sign in and press **Allow**, we send them back to your `redirect_uri` with
`?code=...`. The redirect must match one we registered, character for character.

## 2. Trade the code for a token

```
POST /api/v1/oauth/token
{"grant_type":"authorization_code","client_id":"eyebrowse","code":"<code>",
 "code_verifier":"<verifier>","redirect_uri":"https://eyebrowse.example/callback"}

200 {"access_token":"...","refresh_token":"...","expires_in":3600,"scope":"profile email"}
```

The code lives two minutes and works once. A wrong verifier is refused, and the code is only
burned when the exchange actually succeeds - so a mistyped verifier does not lock the person out of
a link they are halfway through.

## 3. Read what you were allowed

```
GET /api/v1/oauth/me
Authorization: Bearer <access_token>

200 {"client_id":"eyebrowse","scope":"profile email",
     "profile":{"user_id":"usr_...","full_name":"...","nickname":"...","language":"kn"},
     "email":"name@eyemail.in"}
```

Fields you did not get a scope for are simply absent. Nothing else about the account is reachable
with this token: no app data, no settings, no way to change anything.

## 4. Refresh

```
POST /api/v1/oauth/token
{"grant_type":"refresh_token","client_id":"eyebrowse","refresh_token":"..."}
```

You get a new pair, and the previous access token stops working immediately. Refresh tokens last 30
days; a refresh that is never used expires.

## 5. Say goodbye

```
POST /api/v1/oauth/revoke
{"token":"<access or refresh token>"}

200 {"status":"revoked"}
```

Both halves die together. Do this when the person signs out of your app, and when they remove it.

---

## What we do not do

- No password ever crosses this boundary. There is nothing for you to store.
- No scope you did not ask for, and no scope we did not register for you.
- Nothing about the person reaches our logs beyond the client id.

## What you must do

- Keep the verifier until the exchange finishes; never send it in the URL.
- Treat the access token as a secret: server side, or the platform keystore on a phone.
- Handle `401` on `/me` as "sign in again", not as an error to show raw.
