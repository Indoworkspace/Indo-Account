from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import time
from typing import Annotated, Any, Literal
from urllib.parse import quote
from uuid import uuid4

import boto3
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response, status, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from mangum import Mangum
from pydantic import BaseModel, EmailStr, Field, field_validator

from .switchboard import policy as app_policy
from .config import settings
from .emailer import EmailConfigurationError, EmailDeliveryError, EyemailSender
from .app_hooks import APP_DELETE_HOOKS, AppHookSender
from .repository import (
    AppPausedError,
    AuthenticationError,
    AuthenticationRateLimitError,
    ConflictError,
    DynamoAccountRepository,
    NotFoundError,
    OtpError,
    OtpRateLimitError,
    PayloadTooLargeError,
    RequestRateLimitError,
    TableNotConfigured,
    WrongAccountKind,
)
from .security import challenge_digest, new_otp_code, new_verification_token, otp_digest, token_digest, pkce_challenge


def internal_app(request: Request) -> tuple[str, str]:
    """Server-to-server calls: no person, one shared key, and the kind the caller names."""
    given = request.headers.get("X-Internal-Key") or ""
    expected = settings.eyemail_internal_secret
    if not expected:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Internal calls are not configured.")
    if not hmac.compare_digest(given, expected):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "That key is not accepted.")
    kind = (request.headers.get("X-Account-Kind") or "personal").strip().lower()
    if kind not in repository.ACCOUNT_KINDS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "An account is either personal or business.")
    return kind, request.headers.get("X-App") or "EYEMAIL"


def address_account(address: str, kind: str) -> str:
    """The address is the identity, so a miss is the one sentence Eyemail expects."""
    try:
        return repository.resolve_account(address, kind)
    except NotFoundError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No mailbox here.") from error


def build_repository() -> DynamoAccountRepository:
    resource = boto3.resource("dynamodb", region_name=settings.aws_region)
    business = (
        resource.Table(settings.business_table) if settings.business_table else None
    )
    return DynamoAccountRepository(
        resource.Table(settings.table_name),
        business,
        session_days=settings.session_days,
        session_max_active=settings.session_max_active,
        session_activity_update_seconds=settings.session_activity_update_seconds,
        otp_max_attempts=settings.otp_max_attempts,
        otp_verification_seconds=settings.otp_verification_seconds,
        app_token_days=settings.app_token_days,
        app_code_seconds=settings.app_code_seconds,
        app_history_limit=settings.app_history_limit,
        app_saved_limit=settings.app_saved_limit,
        app_box_max_bytes=settings.app_box_max_bytes,
        app_max_sessions=settings.app_max_sessions,
    )


repository = build_repository()
# Eyemail is the only mail transport. It stores internal mail in Firestore and relays
# external mail itself, so this service no longer talks to SES at all.
app_hooks = AppHookSender(
    settings.eyemail_backend_url,
    secret=settings.eyemail_internal_secret,
    timeout=settings.eyemail_timeout_seconds,
    app_bases={"sankalp": settings.sankalp_backend_url},
)
email_sender = EyemailSender(
    settings.eyemail_backend_url,
    secret=settings.eyemail_internal_secret,
    sender_name="Indo Security Team",
    timeout=settings.eyemail_timeout_seconds,
)
# Lambda does not configure logging, so the root logger stays at WARNING and every
# `logger.info` was silently dropped — only exceptions ever reached CloudWatch, which made a
# quiet log look like proof that nothing happened. Give the root logger a handler and a level
# once, so each decision is visible.
if not logging.getLogger().handlers:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(levelname)s %(name)s %(message)s")
else:
    logging.getLogger().setLevel(os.getenv("LOG_LEVEL", "INFO"))
logger = logging.getLogger(__name__)
app = FastAPI(title="Indo Account API", version="1.0.0", docs_url=None, redoc_url=None)


def add_security_headers(response: Response) -> Response:
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.middleware("http")
async def api_security_middleware(request: Request, call_next):
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            body_size = int(content_length)
        except ValueError:
            return add_security_headers(JSONResponse(status_code=400, content={"detail": "Invalid Content-Length header."}))
        if body_size > settings.max_request_bytes:
            return add_security_headers(JSONResponse(status_code=413, content={"detail": "Request body is too large."}))
        content_type = request.headers.get("content-type", "").lower()
        if (
            body_size > 0
            and request.url.path.startswith("/api/")
            and request.method in {"POST", "PATCH", "DELETE"}
            and not content_type.startswith("application/json")
        ):
            return add_security_headers(JSONResponse(status_code=415, content={"detail": "Content-Type must be application/json."}))

    response = await call_next(request)
    return add_security_headers(response)


class EmailOtpRequest(BaseModel):
    email: EmailStr


class EmailOtpVerify(BaseModel):
    email: EmailStr
    code: str = Field(pattern=r"^\d{6}$")


class RecoveryEmailOtpRequest(BaseModel):
    email: EmailStr


class RecoveryEmailOtpVerify(BaseModel):
    email: EmailStr
    code: str = Field(pattern=r"^\d{6}$")


RESERVED_INDO_IDS = {
    "admin", "administrator", "support", "noreply", "verify", "security", "indo",
    "indoworkspace", "eyesearch", "sankalp", "eyebrowse", "help", "billing", "account", "privacy",
}


def normalize_indo_handle(value: str) -> str:
    handle = value.strip().lower().removesuffix("@eyemail.in")
    valid = bool(re.fullmatch(r"[a-z0-9](?:[a-z0-9._]{4,28}[a-z0-9])", handle))
    if not valid or ".." in handle or "__" in handle or handle in RESERVED_INDO_IDS:
        raise ValueError("Use 6–30 lowercase letters, numbers, dots, or underscores. Start and end with a letter or number.")
    return handle


class IndoIdAvailabilityRequest(BaseModel):
    handle: str = Field(min_length=6, max_length=41)

    @field_validator("handle")
    @classmethod
    def valid_handle(cls, value: str) -> str:
        return normalize_indo_handle(value)


class SignupRequest(BaseModel):
    full_name: str = Field(min_length=2, max_length=80)
    nickname: str = Field(default="", max_length=30)
    handle: str = Field(min_length=6, max_length=41, pattern=r"^[a-z0-9._]+(?:@eyemail\.in)?$")
    secondary_email: EmailStr
    email_verification_token: str | None = Field(default=None, min_length=32, max_length=512)
    phone: str = Field(pattern=r"^(?:\+?91)?[6-9]\d{9}$")
    dob: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    language: str = Field(default="en", pattern=r"^(en|hi|kn|te|ta|ml|mr|bn|gu|pa|or|as|ur|ne|sa|kok)$")
    gender: str | None = None
    password: str = Field(min_length=8, max_length=64)
    device: str = Field(default="Web browser", max_length=120)
    kind: str = Field(default="personal", pattern=r"^(personal|business)$")
    handoff_app: str | None = Field(default=None, max_length=24)

    @field_validator("handle")
    @classmethod
    def valid_handle(cls, value: str) -> str:
        return normalize_indo_handle(value)

    @field_validator("password")
    @classmethod
    def strong_password(cls, value: str) -> str:
        tests = (any(c.islower() for c in value), any(c.isupper() for c in value), any(c.isdigit() for c in value), any(not c.isalnum() for c in value))
        if not all(tests):
            raise ValueError("Password must include uppercase, lowercase, number, and symbol.")
        return value


class LoginRequest(BaseModel):
    identifier: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=64)
    device: str = Field(default="Web browser", max_length=120)
    kind: str = Field(default="personal", pattern=r"^(personal|business)$")
    # set to an app key when the person should be handed back with a one-time code
    handoff_app: str | None = Field(default=None, max_length=24)


class PasswordResetRequest(BaseModel):
    identifier: str = Field(min_length=3, max_length=254)
    kind: str = Field(default="personal", pattern=r"^(personal|business)$")


class PasswordResetVerify(BaseModel):
    identifier: str = Field(min_length=3, max_length=254)
    kind: str = Field(default="personal", pattern=r"^(personal|business)$")
    code: str = Field(pattern=r"^\d{6}$")


class PasswordResetComplete(BaseModel):
    reset_token: str = Field(min_length=32, max_length=512)
    new_password: str = Field(min_length=8, max_length=64)

    @field_validator("new_password")
    @classmethod
    def strong_password(cls, value: str) -> str:
        tests = (any(c.islower() for c in value), any(c.isupper() for c in value), any(c.isdigit() for c in value), any(not c.isalnum() for c in value))
        if not all(tests):
            raise ValueError("Password must include uppercase, lowercase, number, and symbol.")
        return value


class ProfileUpdate(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=80)
    nickname: str | None = Field(default=None, min_length=2, max_length=30)
    gender: str | None = Field(default=None, max_length=40)
    dob: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    language: str | None = Field(default=None, pattern=r"^(en|hi|kn|te|ta|ml|mr|bn|gu|pa|or|as|ur|ne|sa|kok)$")
    profile_photo: str | None = Field(default=None, max_length=2_000_000)
    home_address: dict[str, str] | None = None
    work_address: dict[str, str] | None = None
    other_address: dict[str, str] | None = None


class AccountStateSync(BaseModel):
    apps: dict[str, dict[str, Any]] | None = None
    notifications: dict[str, bool] | None = None
    billing: dict[str, Any] | None = None


class TwoStepUpdate(BaseModel):
    enabled: bool
    verification_token: str | None = Field(default=None, min_length=32, max_length=512)


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=64)
    new_password: str = Field(min_length=8, max_length=64)
    verification_token: str | None = Field(default=None, min_length=32, max_length=512)

    @field_validator("new_password")
    @classmethod
    def strong_password(cls, value: str) -> str:
        tests = (any(c.islower() for c in value), any(c.isupper() for c in value), any(c.isdigit() for c in value), any(not c.isalnum() for c in value))
        if not all(tests):
            raise ValueError("Password must include uppercase, lowercase, number, and symbol.")
        return value


SecurityAction = Literal["change_password", "disable_two_step", "delete_account", "export_data"]


class SecurityOtpRequest(BaseModel):
    action: SecurityAction


class SecurityOtpVerify(BaseModel):
    action: SecurityAction
    code: str = Field(pattern=r"^\d{6}$")


class AccountDelete(BaseModel):
    verification_token: str | None = Field(default=None, min_length=32, max_length=512)


class AccountExport(BaseModel):
    verification_token: str = Field(min_length=32, max_length=512)


class SupportRequest(BaseModel):
    category: Literal["Account access", "Security", "Personal information", "Data & privacy", "Other"]
    message: str = Field(min_length=20, max_length=2000)


AppKey = Literal["SANKALPA", "EYESEARCH", "EYEBROWSE", "EYEMAIL"]


class AppAuthorizeRequest(BaseModel):
    redirect: str = Field(min_length=8, max_length=200)
    code_challenge: str = Field(min_length=43, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    state: str = Field(default="", max_length=200)


class AppSessionExchange(BaseModel):
    app: AppKey
    code: str = Field(min_length=32, max_length=200)
    code_verifier: str = Field(min_length=43, max_length=128, pattern=r"^[A-Za-z0-9._~-]+$")
    device: str = Field(default="Indo app", max_length=120)


class SecurityEventDelete(BaseModel):
    ids: list[str] | None = Field(default=None, max_length=200)


class PanelSessionRequest(BaseModel):
    device: str = Field(default="Indo app", max_length=120)


class AppStatusUpdate(BaseModel):
    status: Literal["Active", "Paused"]


class AppPreferencesUpdate(BaseModel):
    preferences: dict[str, Any] = Field(default_factory=dict)


class OAuthAuthorize(BaseModel):
    client_id: str = Field(min_length=2, max_length=64)
    redirect_uri: str = Field(min_length=8, max_length=500)
    scope: str = Field(default="profile", max_length=120)
    code_challenge: str = Field(min_length=43, max_length=128)


class OAuthTokenRequest(BaseModel):
    grant_type: str = Field(default="authorization_code", max_length=40)
    client_id: str = Field(min_length=2, max_length=64)
    code: str = Field(default="", max_length=200)
    code_verifier: str = Field(default="", max_length=128)
    redirect_uri: str = Field(default="", max_length=500)
    refresh_token: str = Field(default="", max_length=200)


class OAuthRevoke(BaseModel):
    token: str = Field(min_length=8, max_length=200)


class SyncRecord(BaseModel):
    id: str = Field(min_length=1, max_length=128)
    updated_at: str = Field(min_length=1, max_length=40)
    deleted: bool = False
    payload: Any = None


class SyncBatch(BaseModel):
    records: list[SyncRecord] = Field(default_factory=list)


class SyncToggle(BaseModel):
    enabled: bool


class AppSavedCreate(BaseModel):
    title: str = Field(default="", max_length=300)
    url: str = Field(min_length=4, max_length=2000)


class AppHistoryEntry(BaseModel):
    url: str | None = Field(default=None, max_length=2000)
    origin: str | None = Field(default=None, max_length=2000)
    title: str | None = Field(default=None, max_length=300)
    visited_at: str | None = Field(default=None, max_length=40)
    visits: int | None = Field(default=None, ge=1, le=1000)


class AppHistoryBatch(BaseModel):
    entries: list[AppHistoryEntry] = Field(min_length=1, max_length=100)


# Registered first-party clients. The redirect prefix must match exactly; a
# redirect to any other scheme or host is refused.
APP_CLIENTS = {
    "SANKALPA": {"name": "Sankalp", "redirect_prefixes": ("sankalp://", "https://sankalp.indoworkspace.in/")},
    "EYESEARCH": {"name": "Eyesearch Search Engine", "redirect_prefixes": ("eyesearch://", "https://eyesearch.indoworkspace.in/")},
    "EYEBROWSE": {"name": "Eyebrowse Browser", "redirect_prefixes": ("indobrowse://",)},
    "EYEMAIL": {
        "name": "Eyemail",
        "redirect_prefixes": (
            "https://eyemail.in/",
            "https://www.eyemail.in/",
            "https://indoworkspace.github.io/eyemail-frontend/",
        ),
    },
}


SECURITY_ACTION_LABELS = {
    "change_password": "changing your password",
    "disable_two_step": "turning off two-step protection",
    "delete_account": "permanently deleting your Indo Account",
    "export_data": "downloading a copy of your Indo Account data",
}


def send_account_alert(
    state: dict[str, Any],
    *,
    subject: str,
    heading: str,
    message: str,
    preference: str | None = "account",
) -> None:
    notifications = state.get("notifications") or {}
    # The mailbox is the person's real address now, so ordinary alerts go there. The recovery
    # address is only a fallback for accounts whose mailbox does not exist yet.
    mailbox = str(state.get("eyemail_id") or "").strip().lower()
    recovery = str(state.get("secondary_email") or "").strip().lower()
    if mailbox:
        destination = mailbox
    elif recovery and state.get("secondary_email_verified"):
        destination = recovery
    else:
        destination = ""
    wanted = preference or "account"
    # One line per decision, so CloudWatch can answer "did a mail go out, and why not"
    # without guessing. Only failures used to be logged, which made a quiet log look like
    # proof that nothing was sent.
    if not destination:
        logger.info("alert skipped preference=%s reason=no_destination", wanted)
        return
    # Nothing is sent unless the user turned that notification on. Verification codes
    # (OTP) are a separate path and are unaffected by these preferences.
    if not notifications.get("security", False):
        logger.info("alert skipped preference=%s reason=security_off", wanted)
        return
    if not notifications.get(wanted, False):
        logger.info("alert skipped preference=%s reason=preference_off", wanted)
        return
    try:
        email_sender.send_account_alert(
            destination,
            subject=subject,
            heading=heading,
            message=message,
        )
        logger.info("alert sent preference=%s", wanted)
    except (EmailConfigurationError, EmailDeliveryError):
        logger.exception("Account action succeeded but its notification email failed")


def bearer_token(authorization: Annotated[str | None, Header()] = None) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sign in is required.")
    return authorization.removeprefix("Bearer ").strip()


def current_user(token: Annotated[str, Depends(bearer_token)]) -> str:
    try:
        return repository.user_from_token(token)
    except AuthenticationError as error:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(error)) from error


def panel_identity(token: Annotated[str, Depends(bearer_token)]) -> tuple[str, str | None]:
    """An account session, or an app token that may only open its own app's panel."""
    # An app token starts with the app key (SANKALPA.<address>.<opaque>); an account token
    # starts with the address itself. Counting dots was wrong: an address carries one of its own.
    head = token.split(".", 1)[0]
    if "@" not in head and head.upper() in repository.APP_DEFAULTS:
        try:
            user_id, app, _session_id = repository.user_from_app_token(token)
        except AuthenticationError as error:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(error)) from error
        return user_id, app
    try:
        return repository.user_from_token(token), None
    except AuthenticationError as error:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(error)) from error


def scoped_user(app: str, identity: tuple[str, str | None]) -> str:
    user_id, token_app = identity
    if token_app is not None and token_app != app:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "This app session can only open its own panel.",
        )
    return user_id


@app.exception_handler(RequestValidationError)
async def validation_handler(_request: Request, error: RequestValidationError):
    errors = error.errors()
    malformed_json = any(item.get("type") == "json_invalid" for item in errors)
    if malformed_json:
        return JSONResponse(status_code=400, content={"detail": "Request body is not valid JSON."})
    sanitized = [
        {
            "loc": list(item.get("loc", ())),
            "msg": item.get("msg", "Invalid value."),
            "type": item.get("type", "value_error"),
        }
        for item in errors
    ]
    return JSONResponse(status_code=422, content={"detail": sanitized})


@app.exception_handler(ConflictError)
async def conflict_handler(_request, error: ConflictError):
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=409, content={"detail": str(error)})


@app.exception_handler(NotFoundError)
async def not_found_handler(_request, error: NotFoundError):
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=404, content={"detail": str(error)})


@app.exception_handler(WrongAccountKind)
async def wrong_account_kind_handler(request: Request, error: WrongAccountKind):
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=400, content={"detail": str(error)})


@app.exception_handler(TableNotConfigured)
async def table_not_configured_handler(request: Request, error: TableNotConfigured):
    from fastapi.responses import JSONResponse

    logger.error("Table not configured path=%s detail=%s", request.url.path, error)
    return JSONResponse(status_code=503, content={"detail": str(error)})


@app.exception_handler(OtpRateLimitError)
async def otp_rate_limit_handler(request: Request, error: OtpRateLimitError):
    from fastapi.responses import JSONResponse
    logger.warning(
        "OTP request rate limited path=%s retry_after=%s",
        request.url.path,
        error.retry_after,
    )
    return JSONResponse(
        status_code=429,
        content={"detail": str(error), "retry_after": error.retry_after},
        headers={"Retry-After": str(error.retry_after)},
    )


@app.exception_handler(RequestRateLimitError)
async def request_rate_limit_handler(request: Request, error: RequestRateLimitError):
    logger.warning(
        "Request rate limited path=%s retry_after=%s",
        request.url.path,
        error.retry_after,
    )
    return JSONResponse(
        status_code=429,
        content={"detail": str(error), "retry_after": error.retry_after},
        headers={"Retry-After": str(error.retry_after)},
    )


@app.exception_handler(OtpError)
async def otp_handler(_request, error: OtpError):
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=400, content={"detail": str(error)})


@app.exception_handler(EmailConfigurationError)
async def email_configuration_handler(_request, error: EmailConfigurationError):
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=503, content={"detail": str(error)})


@app.exception_handler(EmailDeliveryError)
async def email_delivery_handler(_request, error: EmailDeliveryError):
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=503, content={"detail": str(error)})


@app.exception_handler(Exception)
async def unexpected_handler(_request, error: Exception):
    """A crash must still say something a person can quote, and the log must keep the trace."""
    from fastapi.responses import JSONResponse

    reference = uuid4().hex[:8]
    logger.exception("Unhandled error %s", reference)
    return JSONResponse(
        status_code=500,
        content={"detail": f"Something went wrong on our side. Reference {reference}."},
    )


@app.exception_handler(PayloadTooLargeError)
async def payload_too_large_handler(_request, error: PayloadTooLargeError):
    return JSONResponse(status_code=413, content={"detail": str(error)})


@app.exception_handler(AppPausedError)
async def app_paused_handler(_request, error: AppPausedError):
    return JSONResponse(status_code=403, content={"detail": str(error)})



def app_session(authorization: Annotated[str | None, Header()] = None) -> tuple[str, str, str]:
    credential = bearer_token(authorization)
    try:
        return repository.user_from_app_token(credential)
    except AuthenticationError as error:
        if credential.count(".") == 1:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "This endpoint requires an app session, not an account session.",
            ) from error
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(error)) from error


def enforce_app_rate_limit(request: Request, user_id: str, app: str, *, write: bool) -> None:
    limit = settings.app_write_limit if write else settings.app_request_limit
    # An app may ask for less than the service allows, never for more.
    try:
        declared = app_policy.policy_for(app)["rate"]
        narrowed = int(declared.get("writes_per_minute" if write else "reads_per_minute") or 0)
        if narrowed > 0:
            limit = min(limit, narrowed)
    except (KeyError, TypeError, ValueError):
        pass
    repository.enforce_public_request_limits(
        "app_write" if write else "app_read",
        f"{app}:{user_id}",
        request_client_ip(request),
        now=int(time.time()),
        window_seconds=settings.app_request_window_seconds,
        subject_limit=limit,
        ip_limit=max(settings.app_request_limit * 3, 120),
    )


@app.get("/api/v1/internal/profile/{address}")
def internal_profile(address: str, kind_and_app: Annotated[tuple[str, str], Depends(internal_app)]) -> dict[str, Any]:
    kind, _app = kind_and_app
    user_id = address_account(address, kind)
    profile = repository.for_kind(kind).profile_for_app(user_id)
    profile["kind"] = kind
    return profile


def _app_key(app: str) -> str:
    """One app name for the path: eyemail -> EYEMAIL, ondrive -> ONDRIVE."""
    return app.strip().upper()


@app.get("/api/v1/internal/apps/{app}/{address}")
def internal_app_read(
    app: str, address: str, kind_and_app: Annotated[tuple[str, str], Depends(internal_app)]
) -> dict[str, Any]:
    kind, _app = kind_and_app
    key = _app_key(app)
    user_id = address_account(address, kind)
    return {"user_id": user_id, "kind": kind, "app": repository.for_kind(kind).read_app_item(user_id, key)}


@app.patch("/api/v1/internal/apps/{app}/{address}")
def internal_app_write(
    app: str,
    address: str,
    payload: dict[str, Any],
    kind_and_app: Annotated[tuple[str, str], Depends(internal_app)],
) -> dict[str, Any]:
    kind, _app = kind_and_app
    key = _app_key(app)
    user_id = address_account(address, kind)
    try:
        state = repository.for_kind(kind).write_app_item(user_id, key, payload)
    except ValueError as error:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(error)) from error
    return {"user_id": user_id, "kind": kind, "app": state}


@app.delete("/api/v1/internal/apps/{app}/{address}/sessions")
@app.delete("/api/v1/internal/apps/{app}/{address}/sessions/all")
def internal_app_revoke(
    app: str, address: str, kind_and_app: Annotated[tuple[str, str], Depends(internal_app)]
) -> dict[str, Any]:
    kind, _app = kind_and_app
    key = _app_key(app)
    user_id = address_account(address, kind)
    return {"revoked": repository.for_kind(kind).revoke_app_sessions(user_id, key)}


@app.get("/health")
def health() -> dict[str, Any]:
    details = repository.table_status()
    return {
        "service": "indo-account-api",
        "version": app.version,
        "ok": details["status"] == "ACTIVE",
        "dynamodb": details,
    }


def request_client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def enforce_otp_request_limits(request: Request, flow: str, subject: str) -> None:
    repository.enforce_otp_request_limits(
        flow,
        subject.strip().lower(),
        request_client_ip(request),
        now=int(time.time()),
        short_window_seconds=settings.otp_rate_window_seconds,
        target_short_limit=settings.otp_target_window_limit,
        target_daily_limit=settings.otp_target_daily_limit,
        ip_short_limit=settings.otp_ip_window_limit,
        ip_daily_limit=settings.otp_ip_daily_limit,
    )


@app.post("/api/v1/auth/email-otp/request", status_code=202)
def request_email_otp(payload: EmailOtpRequest, request: Request) -> dict[str, Any]:
    if len(settings.otp_hash_secret) < 32:
        raise EmailConfigurationError("Email verification is not configured yet.")
    email = str(payload.email).strip().lower()
    enforce_otp_request_limits(request, "signup", email)
    if repository.email_registered(email):
        raise ConflictError("This recovery email is already registered.")

    code = new_otp_code()
    code_hash = otp_digest(email, code, settings.otp_hash_secret)
    now = int(time.time())
    repository.store_signup_otp(
        email,
        code_hash,
        expires_at=now + settings.otp_ttl_seconds,
        resend_after=now + settings.otp_resend_seconds,
    )
    try:
        email_sender.send_signup_otp(email, code)
    except (EmailConfigurationError, EmailDeliveryError):
        repository.discard_signup_otp(email, code_hash)
        raise
    return {
        "message": "Verification code sent.",
        "expires_in": settings.otp_ttl_seconds,
        "resend_after": settings.otp_resend_seconds,
    }


@app.post("/api/v1/auth/indo-id/availability")
def indo_id_availability(payload: IndoIdAvailabilityRequest, request: Request) -> dict[str, Any]:
    handle = payload.handle
    repository.enforce_public_request_limits(
        "indo_id_availability",
        handle,
        request_client_ip(request),
        now=int(time.time()),
        window_seconds=settings.id_rate_window_seconds,
        subject_limit=settings.id_rate_target_limit,
        ip_limit=settings.id_rate_ip_limit,
    )
    return {
        "handle": handle,
        "indo_id": f"{handle}@eyemail.in",
        "available": repository.indo_id_available(handle),
    }


@app.post("/api/v1/auth/email-otp/verify")
def verify_email_otp(payload: EmailOtpVerify) -> dict[str, Any]:
    if len(settings.otp_hash_secret) < 32:
        raise EmailConfigurationError("Email verification is not configured yet.")
    email = str(payload.email).strip().lower()
    code_hash = otp_digest(email, payload.code, settings.otp_hash_secret)
    verification_token = repository.verify_signup_otp(email, code_hash)
    return {
        "verification_token": verification_token,
        "expires_in": settings.otp_verification_seconds,
    }


@app.post("/api/v1/auth/signup", status_code=201)
def signup(payload: SignupRequest) -> dict[str, Any]:
    profile, token = repository.for_kind(payload.kind).create_account(
        payload.model_dump(),
        require_email_verification=settings.require_signup_email_otp,
    )
    answer: dict[str, Any] = {"token": token, "profile": profile}
    if payload.handoff_app:
        try:
            answer["code"] = repository.for_kind(payload.kind).issue_handoff_code(
                str(profile.get("user_id") or ""),
                payload.handoff_app,
                str(profile.get("eyemail_id") or ""),
            )
        except ValueError as error:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(error)) from error
    return answer


@app.post("/api/v1/auth/login")
def login(payload: LoginRequest, request: Request) -> dict[str, Any]:
    try:
        profile, token = repository.for_kind(payload.kind).authenticate(
            payload.identifier,
            payload.password,
            payload.device,
            client_ip=request_client_ip(request),
            rate_window_seconds=settings.login_rate_window_seconds,
            account_failure_limit=settings.login_account_failure_limit,
            ip_failure_limit=settings.login_ip_failure_limit,
        )
        send_account_alert(
            profile,
            subject="New sign-in to your Indo Account",
            heading="New sign-in detected",
            message=f"Your Indo Account was signed in on {payload.device}.",
            preference="signin",
        )
        answer: dict[str, Any] = {"token": token, "profile": profile}
        if payload.handoff_app:
            try:
                answer["code"] = repository.for_kind(payload.kind).issue_handoff_code(
                    str(profile.get("user_id") or profile.get("eyemail_id") or ""),
                    payload.handoff_app,
                )
            except ValueError as error:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, str(error)) from error
        return answer
    except AuthenticationRateLimitError as error:
        if error.newly_blocked and error.user_id:
            try:
                send_account_alert(
                    repository.get_account_state(error.user_id),
                    subject="Suspicious sign-in attempts were blocked",
                    heading="Sign-in attempts blocked",
                    message="Repeated unsuccessful sign-in attempts against your Indo Account were temporarily blocked.",
                    preference=None,
                )
            except (NotFoundError, AuthenticationError):
                logger.exception("Could not send the sign-in protection alert")
        raise
    except AuthenticationError as error:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(error)) from error


def password_reset_request_response(*, resend_after: int | None = None) -> dict[str, Any]:
    return {
        "message": "If the account is registered, a verification code was sent to its recovery email.",
        "expires_in": settings.otp_ttl_seconds,
        "resend_after": resend_after or settings.otp_resend_seconds,
    }


@app.post("/api/v1/auth/password-reset/request", status_code=202)
def request_password_reset(payload: PasswordResetRequest, request: Request) -> dict[str, Any]:
    if len(settings.otp_hash_secret) < 32:
        raise EmailConfigurationError("Email verification is not configured yet.")

    target = repository.for_kind(payload.kind).password_reset_target(payload.identifier)
    rate_subject = target[0] if target else payload.identifier.strip().lower()
    try:
        enforce_otp_request_limits(request, "password_reset", rate_subject)
    except OtpRateLimitError as error:
        return password_reset_request_response(resend_after=error.retry_after)
    if not target:
        # Keep the public response identical so account existence is not disclosed.
        challenge_digest(
            "password_reset",
            payload.identifier.strip().lower(),
            new_otp_code(),
            settings.otp_hash_secret,
        )
        return password_reset_request_response()

    user_id, email = target
    code = new_otp_code()
    code_hash = challenge_digest("password_reset", user_id, code, settings.otp_hash_secret)
    now = int(time.time())
    try:
        repository.store_password_reset_otp(
            user_id,
            email,
            code_hash,
            expires_at=now + settings.otp_ttl_seconds,
            resend_after=now + settings.otp_resend_seconds,
        )
    except OtpRateLimitError as error:
        return password_reset_request_response(resend_after=error.retry_after)

    try:
        email_sender.send_password_reset_otp(email, code)
    except (EmailConfigurationError, EmailDeliveryError):
        repository.discard_password_reset_otp(user_id, code_hash)
        return password_reset_request_response()
    return password_reset_request_response()


@app.post("/api/v1/auth/password-reset/verify")
def verify_password_reset(payload: PasswordResetVerify) -> dict[str, Any]:
    repository.table_for(payload.kind)  # an unconfigured table is refused here
    if len(settings.otp_hash_secret) < 32:
        raise EmailConfigurationError("Email verification is not configured yet.")
    target = repository.password_reset_target(payload.identifier)
    if not target:
        raise OtpError("This verification code has expired. Request a new code.")
    user_id, _email = target
    code_hash = challenge_digest("password_reset", user_id, payload.code, settings.otp_hash_secret)
    reset_token = repository.verify_password_reset_otp(user_id, code_hash)
    return {"reset_token": reset_token, "expires_in": settings.otp_verification_seconds}


@app.post(
    "/api/v1/auth/password-reset/complete",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def complete_password_reset(payload: PasswordResetComplete) -> Response:
    user_id = repository.complete_password_reset(payload.reset_token, payload.new_password)
    send_account_alert(
        repository.get_account_state(user_id),
        subject="Your Indo Account password was reset",
        heading="Password reset completed",
        message="Your password was reset using recovery email verification. All active device sessions were signed out.",
        preference=None,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post("/api/v1/auth/logout", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def logout(token: Annotated[str, Depends(bearer_token)]) -> Response:
    try:
        user_id = repository.user_from_token(token)
        repository.record_security_event(user_id, "signout", "Signed out", "An Indo Account browser session was signed out.")
    except AuthenticationError:
        pass
    repository.revoke_token(token)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get("/api/v1/me")
def me(token: Annotated[str, Depends(bearer_token)]) -> dict[str, Any]:
    try:
        user_id = repository.user_from_token(token)
        return repository.get_account_state(user_id, current_token=token)
    except AuthenticationError as error:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(error)) from error
    except NotFoundError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(error)) from error


@app.patch("/api/v1/me")
def update_me(payload: ProfileUpdate, user_id: Annotated[str, Depends(current_user)]) -> dict[str, Any]:
    changes = payload.model_dump(exclude_none=True)
    state = repository.update_profile(user_id, changes)
    if changes:
        send_account_alert(
            state,
            subject="Your Indo Account profile changed",
            heading="Personal information updated",
            message="Personal information in your Indo Account was updated.",
            preference="account",
        )
    return state


@app.post("/api/v1/me/recovery-email/request", status_code=202)
def request_recovery_email_otp(
    payload: RecoveryEmailOtpRequest,
    request: Request,
    user_id: Annotated[str, Depends(current_user)],
) -> dict[str, Any]:
    if len(settings.otp_hash_secret) < 32:
        raise EmailConfigurationError("Email verification is not configured yet.")
    email = repository.recovery_email_target(user_id, str(payload.email))
    enforce_otp_request_limits(request, "recovery_email", user_id)
    code = new_otp_code()
    code_hash = challenge_digest("recovery_email", f"{user_id}:{email}", code, settings.otp_hash_secret)
    now = int(time.time())
    repository.store_recovery_email_otp(
        user_id,
        email,
        code_hash,
        expires_at=now + settings.otp_ttl_seconds,
        resend_after=now + settings.otp_resend_seconds,
    )
    try:
        email_sender.send_recovery_email_otp(email, code)
    except (EmailConfigurationError, EmailDeliveryError):
        repository.discard_recovery_email_otp(user_id, code_hash)
        raise
    return {
        "message": "Verification code sent.",
        "expires_in": settings.otp_ttl_seconds,
        "resend_after": settings.otp_resend_seconds,
    }


@app.post("/api/v1/me/recovery-email/verify")
def verify_recovery_email_otp(
    payload: RecoveryEmailOtpVerify,
    user_id: Annotated[str, Depends(current_user)],
    token: Annotated[str, Depends(bearer_token)],
) -> dict[str, Any]:
    if len(settings.otp_hash_secret) < 32:
        raise EmailConfigurationError("Email verification is not configured yet.")
    email = str(payload.email).strip().lower()
    code_hash = challenge_digest(
        "recovery_email",
        f"{user_id}:{email}",
        payload.code,
        settings.otp_hash_secret,
    )
    previous = repository.get_account_state(user_id)
    state = repository.verify_recovery_email_otp(user_id, email, code_hash)
    # The recovery email is the other way into the account, so the same rule applies.
    try:
        keep = repository.current_session_id(user_id, token)
    except AuthenticationError:
        keep = None
    repository.revoke_all_sessions(user_id, keep_session_id=keep)
    send_account_alert(
        previous,
        subject="Your Indo Account recovery email changed",
        heading="Recovery email changed",
        message=f"The recovery email on your Indo Account was changed to {email}.",
        preference=None,
    )
    send_account_alert(
        state,
        subject="Your Indo Account recovery email changed",
        heading="Recovery email updated",
        message="Your recovery email was verified and updated successfully.",
        preference="account",
    )
    return state


@app.post("/api/v1/me/security-otp/request", status_code=202)
def request_security_otp(
    payload: SecurityOtpRequest,
    request: Request,
    user_id: Annotated[str, Depends(current_user)],
) -> dict[str, Any]:
    if len(settings.otp_hash_secret) < 32:
        raise EmailConfigurationError("Email verification is not configured yet.")
    enforce_otp_request_limits(request, "security_action", user_id)
    email = repository.security_otp_target(user_id)
    code = new_otp_code()
    code_hash = challenge_digest(
        "security_action",
        f"{user_id}:{payload.action}",
        code,
        settings.otp_hash_secret,
    )
    now = int(time.time())
    repository.store_security_otp(
        user_id,
        payload.action,
        email,
        code_hash,
        expires_at=now + settings.otp_ttl_seconds,
        resend_after=now + settings.otp_resend_seconds,
    )
    try:
        email_sender.send_security_action_otp(
            email,
            code,
            SECURITY_ACTION_LABELS[payload.action],
        )
    except (EmailConfigurationError, EmailDeliveryError):
        repository.discard_security_otp(user_id, payload.action, code_hash)
        raise
    return {
        "message": "Security verification code sent.",
        "expires_in": settings.otp_ttl_seconds,
        "resend_after": settings.otp_resend_seconds,
    }


@app.post("/api/v1/me/security-otp/verify")
def verify_security_otp(
    payload: SecurityOtpVerify,
    user_id: Annotated[str, Depends(current_user)],
) -> dict[str, Any]:
    if len(settings.otp_hash_secret) < 32:
        raise EmailConfigurationError("Email verification is not configured yet.")
    code_hash = challenge_digest(
        "security_action",
        f"{user_id}:{payload.action}",
        payload.code,
        settings.otp_hash_secret,
    )
    verification_token = repository.verify_security_otp(user_id, payload.action, code_hash)
    return {
        "verification_token": verification_token,
        "expires_in": settings.otp_verification_seconds,
    }


@app.patch("/api/v1/me/state")
def sync_me(payload: AccountStateSync, user_id: Annotated[str, Depends(current_user)]) -> dict[str, Any]:
    return repository.sync_account_state(user_id, payload.model_dump(exclude_none=True))


@app.patch("/api/v1/me/two-step")
def update_two_step(payload: TwoStepUpdate, user_id: Annotated[str, Depends(current_user)]) -> dict[str, Any]:
    state = repository.set_two_step(
        user_id,
        payload.enabled,
        verification_token=payload.verification_token,
        require_verification=settings.require_sensitive_action_otp,
    )
    send_account_alert(
        state,
        subject="Indo Account two-step protection changed",
        heading=f"Two-step protection turned {'on' if payload.enabled else 'off'}",
        message=f"Recovery email OTP protection was turned {'on' if payload.enabled else 'off'} for your Indo Account.",
        preference=None,
    )
    return state


@app.post("/api/v1/me/password", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def change_password(
    payload: PasswordChange,
    user_id: Annotated[str, Depends(current_user)],
    token: Annotated[str, Depends(bearer_token)],
) -> Response:
    try:
        repository.change_password(
            user_id,
            payload.current_password,
            payload.new_password,
            verification_token=payload.verification_token,
            require_verification=settings.require_sensitive_action_otp,
        )
    except AuthenticationError as error:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(error)) from error
    # A new password must not leave old sessions alive: a stolen device keeps its
    # token otherwise. The device that made the change stays signed in.
    try:
        keep = repository.current_session_id(user_id, token)
    except AuthenticationError:
        keep = None
    repository.revoke_all_sessions(user_id, keep_session_id=keep)
    send_account_alert(
        repository.get_account_state(user_id),
        subject="Your Indo Account password changed",
        heading="Password changed",
        message="Your Indo Account password was updated successfully.",
        preference=None,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post("/api/v1/me/export")
def export_me(payload: AccountExport, user_id: Annotated[str, Depends(current_user)]) -> dict[str, Any]:
    exported = repository.export_account_data(user_id, payload.verification_token)
    send_account_alert(
        repository.get_account_state(user_id),
        subject="Your Indo Account data was downloaded",
        heading="Account data downloaded",
        message="A secure JSON copy of your Indo Account data was downloaded.",
        preference=None,
    )
    return exported


@app.post("/api/v1/me/support", status_code=201)
def create_support_request(
    payload: SupportRequest,
    user_id: Annotated[str, Depends(current_user)],
) -> dict[str, str]:
    state = repository.get_account_state(user_id)
    if not settings.support_to_email:
        raise EmailConfigurationError("Support requests are not configured yet.")
    reference = f"INDO-{time.strftime('%Y%m%d')}-{uuid4().hex[:6].upper()}"
    email_sender.send_support_request(
        settings.support_to_email,
        reference=reference,
        user_name=str(state.get("full_name") or "Indo Account user"),
        user_email=str(state.get("secondary_email") or ""),
        user_id=user_id,
        category=payload.category,
        message=payload.message.strip(),
    )
    repository.record_security_event(
        user_id,
        "support",
        "Support request submitted",
        f"Support request {reference} was submitted under {payload.category}.",
    )
    try:
        email_sender.send_support_confirmation(str(state.get("secondary_email") or ""), reference=reference)
    except (EmailConfigurationError, EmailDeliveryError):
        logger.exception("Support request succeeded but confirmation email failed")
    return {"reference": reference, "message": "Your support request was sent."}


@app.delete("/api/v1/me/security-events")
def delete_security_events(
    user_id: Annotated[str, Depends(current_user)],
    payload: SecurityEventDelete | None = None,
) -> dict[str, int]:
    ids = payload.ids if payload else None
    # Removed means removed: nothing is written back, so the entry is gone from the
    # table and from every list that reads it, including the data export.
    return {"removed": repository.delete_security_events(user_id, ids)}


@app.delete(
    "/api/v1/me/sessions/{session_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def sign_out_session(
    session_id: str,
    user_id: Annotated[str, Depends(current_user)],
) -> Response:
    try:
        repository.revoke_session(user_id, session_id)
    except NotFoundError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(error)) from error
    send_account_alert(
        repository.get_account_state(user_id),
        subject="A device was signed out of your Indo Account",
        heading="Device signed out",
        message="An active device session was removed from your Indo Account.",
        preference="signin",
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.delete("/api/v1/me/sessions")
def sign_out_sessions(
    include_current: bool,
    token: Annotated[str, Depends(bearer_token)],
) -> dict[str, int]:
    try:
        user_id = repository.user_from_token(token)
        removed = repository.revoke_sessions(
            user_id,
            current_token=token,
            include_current=include_current,
        )
    except AuthenticationError as error:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(error)) from error
    if removed:
        send_account_alert(
            repository.get_account_state(user_id),
            subject="Devices were signed out of your Indo Account",
            heading="Device sessions removed",
            message=f"{removed} active device session{'s were' if removed != 1 else ' was'} removed from your Indo Account.",
            preference="signin",
        )
    return {"removed": removed}


@app.delete(
    "/api/v1/me",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def delete_me(
    user_id: Annotated[str, Depends(current_user)],
    payload: AccountDelete | None = None,
) -> Response:
    state = repository.get_account_state(user_id)
    # The account is marked first and its data is kept: it is erased only once every app that
    # keeps data of its own has said that its copy is gone.
    pending = list(APP_DELETE_HOOKS)
    repository.begin_account_deletion(
        user_id,
        apps=pending,
        verification_token=payload.verification_token if payload else None,
        require_verification=settings.require_account_delete_otp,
    )
    address = str(state.get("eyemail_id") or user_id)
    remaining = [app_key for app_key in pending if not app_hooks.account_deleted(address, app=app_key)]
    if remaining:
        # An app has not confirmed yet: the account waits, and the retry job asks again.
        repository.set_deletion_pending_apps(
            user_id, remaining, attempts=1, next_try_at=int(time.time()) + 60
        )
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    repository.finish_account_deletion(user_id)
    send_account_alert(
        state,
        subject="Your Indo Account was deleted",
        heading="Account deleted",
        message="Your Indo Account, sessions, lookup records, and account data were permanently deleted.",
        preference=None,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------------
# App data — panel surface (authenticated with the account session)
# ---------------------------------------------------------------------------


@app.get("/api/v1/me/apps")
def list_apps(user_id: Annotated[str, Depends(current_user)]) -> dict[str, Any]:
    return {"apps": repository.list_app_boxes(user_id)}


@app.get("/api/v1/me/apps/{app}")
def get_app_box(app: AppKey, identity: Annotated[tuple[str, str | None], Depends(panel_identity)]) -> dict[str, Any]:
    return repository.get_app_box(scoped_user(app, identity), app)


@app.patch("/api/v1/me/apps/{app}")
def update_app_status(
    app: AppKey,
    payload: AppStatusUpdate,
    identity: Annotated[tuple[str, str | None], Depends(panel_identity)],
) -> dict[str, Any]:
    return repository.set_app_status(scoped_user(app, identity), app, payload.status)


@app.post("/api/v1/me/apps/{app}/authorize", status_code=201)
def authorize_app(
    app: AppKey,
    payload: AppAuthorizeRequest,
    user_id: Annotated[str, Depends(current_user)],
) -> dict[str, Any]:
    client = APP_CLIENTS[app]
    if not payload.redirect.startswith(client["redirect_prefixes"]):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "That redirect address is not registered for this app.")
    code = new_verification_token()
    repository.create_app_code(user_id, app, token_digest(code), payload.code_challenge)
    separator = "&" if "?" in payload.redirect else "?"
    return {
        "redirect_url": f"{payload.redirect}{separator}code={quote(code)}&state={quote(payload.state)}",
        "expires_in": settings.app_code_seconds,
        "app": {"key": app, "name": client["name"]},
    }


@app.delete(
    "/api/v1/me/apps/{app}/sessions",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def revoke_app_access(app: AppKey, identity: Annotated[tuple[str, str | None], Depends(panel_identity)]) -> Response:
    repository.revoke_app_sessions(scoped_user(app, identity), app)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.delete(
    "/api/v1/me/apps/{app}/sessions/{session_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def revoke_one_app_session(
    app: AppKey,
    session_id: str,
    identity: Annotated[tuple[str, str | None], Depends(panel_identity)],
) -> Response:
    repository.revoke_app_sessions(scoped_user(app, identity), app, session_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.delete("/api/v1/me/apps/{app}/history")
def clear_app_history_box(app: AppKey, identity: Annotated[tuple[str, str | None], Depends(panel_identity)]) -> dict[str, Any]:
    return repository.clear_app_history(scoped_user(app, identity), app)


@app.delete("/api/v1/me/apps/{app}/data")
def clear_app_box(app: AppKey, identity: Annotated[tuple[str, str | None], Depends(panel_identity)]) -> dict[str, Any]:
    return repository.clear_app_data(scoped_user(app, identity), app)


@app.get("/api/v1/me/apps/{app}/export")
def export_app_box(app: AppKey, identity: Annotated[tuple[str, str | None], Depends(panel_identity)]) -> dict[str, Any]:
    return repository.export_app_box(scoped_user(app, identity), app)


# ---------------------------------------------------------------------------
# App data — app surface (authenticated with an app-scoped token)
#
# The app key comes from the token itself, never from the path, so an app
# cannot even name another app's box.
# ---------------------------------------------------------------------------


def identity_block(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "user_id": state.get("user_id"),
        "indo_id": state.get("eyemail_id"),
        "full_name": state.get("full_name"),
        "nickname": state.get("nickname"),
        "language": state.get("language"),
    }


def oauth_scope_list(raw: str, allowed: list[str], client_id: str) -> list[str]:
    wanted = [part for part in raw.replace(",", " ").split() if part]
    if not wanted:
        wanted = ["profile"]
    for scope in wanted:
        if scope not in allowed:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"This app cannot ask for {scope}.")
    # An app we control has a switchboard file, and its file wins. An outside developer has none -
    # for those, what we registered for them is the limit, which `allowed` already checked above.
    try:
        declared = app_policy.scopes_for(client_id.upper())
    except KeyError:
        declared = None
    if declared is not None:
        for scope in wanted:
            if scope not in declared:
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST,
                    f"{client_id} is not allowed {scope} by its own rules.",
                )
    return wanted


@app.post("/api/v1/oauth/authorize")
def oauth_authorize(
    payload: OAuthAuthorize,
    request: Request,
    user_id: Annotated[str, Depends(current_user)],
) -> dict[str, Any]:
    """Called by the panel once the person has seen what the app is asking for."""
    client = repository.get_oauth_client(payload.client_id)
    if payload.redirect_uri not in (client.get("redirect_uris") or []):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "That address is not registered for this app.")
    scope = oauth_scope_list(payload.scope, list(client.get("scopes") or []), payload.client_id)
    code = repository.issue_oauth_code(
        client_id=payload.client_id,
        user_id=user_id,
        redirect_uri=payload.redirect_uri,
        scope=scope,
        code_challenge=payload.code_challenge,
    )
    separator = "&" if "?" in payload.redirect_uri else "?"
    return {
        "code": code,
        "redirect_to": f"{payload.redirect_uri}{separator}code={code}",
        "scope": " ".join(scope),
        "app": client.get("name"),
    }


class HandoffTokenRequest(BaseModel):
    code: str = Field(min_length=20, max_length=200)
    client_id: str = Field(min_length=2, max_length=64)


@app.post("/api/v1/oauth/token")
@app.post("/api/v1/internal/token")
def internal_token(payload: HandoffTokenRequest, kind_and_app: Annotated[tuple[str, str], Depends(internal_app)]) -> dict[str, Any]:
    """Swap a handoff code for a token. Called by the app's server, never by a browser."""
    kind, _app = kind_and_app
    try:
        record = repository.for_kind(kind).consume_handoff_code(payload.code, payload.client_id)
    except AuthenticationError as error:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This code is no longer valid.") from error
    issued = repository.for_kind(kind).issue_oauth_token(
        user_id=record["user_id"], client_id=payload.client_id, scope=["profile", "email"]
    )
    try:
        profile = repository.for_kind(kind).get_profile(record["user_id"])
    except NotFoundError:
        profile = {}
    return {
        "access_token": issued["access_token"],
        "refresh_token": issued["refresh_token"],
        "token_type": "Bearer",
        "expires_in": issued["expires_in"],
        "scope": issued["scope"],
        "user_id": record["user_id"],
        # the address itself, because a mailbox is keyed by it
        "eyemail_id": profile.get("eyemail_id") or record.get("eyemail_id"),
        "full_name": profile.get("full_name"),
    }


class HandoffRefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=20, max_length=200)
    client_id: str = Field(min_length=2, max_length=64)


@app.post("/api/v1/internal/token/refresh")
def internal_token_refresh(
    payload: HandoffRefreshRequest,
    kind_and_app: Annotated[tuple[str, str], Depends(internal_app)],
) -> dict[str, Any]:
    """A fresh access token from the refresh token, for an app's own server."""
    kind, _app = kind_and_app
    try:
        issued = repository.for_kind(kind).refresh_oauth_token(payload.refresh_token, payload.client_id)
        record = repository.for_kind(kind).oauth_access(issued["access_token"])
    except AuthenticationError as error:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "That sign-in has expired. Sign in again.") from error
    try:
        profile = repository.for_kind(kind).get_profile(str(record["user_id"]))
    except NotFoundError:
        profile = {}
    return {
        "access_token": issued["access_token"],
        "refresh_token": issued["refresh_token"],
        "token_type": "Bearer",
        "expires_in": issued["expires_in"],
        "scope": issued["scope"],
        "user_id": record["user_id"],
        "eyemail_id": profile.get("eyemail_id"),
        "full_name": profile.get("full_name"),
    }


@app.get("/api/v1/internal/token")
def internal_token_check(authorization: Annotated[str | None, Header()] = None,
                         kind_and_app: Annotated[tuple[str, str], Depends(internal_app)] = (("personal", "EYEMAIL"))) -> dict[str, Any]:
    """Is the token we hold still good, and whose is it."""
    kind, _app = kind_and_app
    token = bearer_token(authorization)
    try:
        record = repository.for_kind(kind).oauth_access(token)
    except AuthenticationError as error:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "That token is no longer valid.") from error
    try:
        profile = repository.for_kind(kind).get_profile(record["user_id"])
    except NotFoundError:
        profile = {}
    return {
        "valid": True,
        "user_id": record["user_id"],
        "eyemail_id": profile.get("eyemail_id"),
        "client_id": record["client_id"],
        "scope": list(record["scope"]),
        "expires_in": max(0, int(record["expires_at"]) - int(time.time())),
    }


def oauth_token(payload: OAuthTokenRequest, request: Request) -> dict[str, Any]:
    repository.enforce_public_request_limits(
        "oauth_token",
        payload.client_id,
        request_client_ip(request),
        now=int(time.time()),
        window_seconds=settings.otp_rate_window_seconds,
        subject_limit=settings.otp_target_window_limit * 4,
        ip_limit=settings.otp_ip_window_limit * 2,
    )
    try:
        if payload.grant_type == "refresh_token":
            return repository.refresh_oauth_token(payload.refresh_token, payload.client_id)
        if payload.grant_type != "authorization_code":
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "Only authorization_code and refresh_token are supported.",
            )
        record = repository.consume_oauth_code(
            payload.code, payload.client_id, payload.redirect_uri, payload.code_verifier
        )
    except AuthenticationError as error:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(error)) from error
    return repository.issue_oauth_token(
        user_id=str(record["user_id"]),
        client_id=payload.client_id,
        scope=list(record.get("scope") or []),
    )


@app.get("/api/v1/oauth/me")
def oauth_me(authorization: Annotated[str | None, Header()] = None) -> dict[str, Any]:
    token = bearer_token(authorization)
    try:
        record = repository.oauth_access(token)
    except AuthenticationError as error:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(error)) from error
    scope = list(record.get("scope") or [])
    state = repository.get_account_state(str(record["user_id"]))
    answer: dict[str, Any] = {"client_id": record.get("client_id"), "scope": " ".join(scope)}
    if "profile" in scope:
        answer["profile"] = {
            "user_id": state.get("user_id"),
            "full_name": state.get("full_name"),
            "nickname": state.get("nickname"),
            "language": state.get("language"),
        }
    if "email" in scope:
        answer["email"] = state.get("eyemail_id")
    if "apps" in scope:
        answer["apps"] = [
            {"key": key, "connected": bool(box.get("connected"))}
            for key, box in (state.get("apps") or {}).items()
        ]
    return answer


@app.post("/api/v1/oauth/revoke")
def oauth_revoke(payload: OAuthRevoke) -> dict[str, str]:
    # Holding the token is the credential: an app revoking its own access must not need a second
    # sign-in just to say goodbye.
    repository.revoke_oauth(payload.token)
    return {"status": "revoked"}


@app.post("/api/v1/app/session", status_code=201)
def exchange_app_code(payload: AppSessionExchange, request: Request) -> dict[str, Any]:
    repository.enforce_public_request_limits(
        "app_session",
        payload.app,
        request_client_ip(request),
        now=int(time.time()),
        window_seconds=settings.otp_rate_window_seconds,
        subject_limit=settings.otp_target_window_limit * 4,
        ip_limit=settings.otp_ip_window_limit * 2,
    )
    record = repository.consume_app_code(payload.app, token_digest(payload.code))
    if not hmac.compare_digest(str(record.get("code_challenge", "")), pkce_challenge(payload.code_verifier)):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This sign-in request could not be verified.")
    user_id = str(record["user_id"])
    issued = repository.issue_app_token(user_id, payload.app, payload.device)
    state = repository.get_account_state(user_id)
    return {
        "token": issued["token"],
        "expires_in": issued["expires_in"],
        "session_id": issued["session_id"],
        "app": {"key": payload.app, "name": APP_CLIENTS[payload.app]["name"]},
        "identity": identity_block(state),
    }


@app.post("/api/v1/app/panel-session", status_code=201)
def create_panel_session(
    payload: PanelSessionRequest,
    request: Request,
    session: Annotated[tuple[str, str, str], Depends(app_session)],
) -> dict[str, Any]:
    """Trade an app token for a short-lived account session.

    The app never holds an account session; it asks for one of these each time the user
    taps Manage, and the panel throws it away when the WebView closes.
    """
    user_id, app, _session_id = session
    enforce_app_rate_limit(request, user_id, app, write=False)
    device = repository.clean_text(f"{APP_CLIENTS[app]['name']} panel on {payload.device}", 120)
    token = repository.create_bearer_session(
        user_id,
        device,
        ttl_seconds=settings.panel_session_seconds,
    )
    repository.record_security_event(
        user_id,
        "app.panel",
        f"{APP_CLIENTS[app]['name']} opened the account panel",
        f"The management panel was opened from {APP_CLIENTS[app]['name']} on {payload.device}.",
    )
    return {"panel_token": token, "expires_in": settings.panel_session_seconds}


@app.get("/api/v1/app/me")
def app_me(
    request: Request,
    session: Annotated[tuple[str, str, str], Depends(app_session)],
) -> dict[str, Any]:
    user_id, app, _session_id = session
    enforce_app_rate_limit(request, user_id, app, write=False)
    return identity_block(repository.get_account_state(user_id))


@app.get("/api/v1/app/state")
def app_state(
    request: Request,
    session: Annotated[tuple[str, str, str], Depends(app_session)],
) -> dict[str, Any]:
    user_id, app, _session_id = session
    enforce_app_rate_limit(request, user_id, app, write=False)
    box = repository.get_app_box(user_id, app)
    return {
        "key": box["key"],
        "name": box["name"],
        "status": box["status"],
        "connected": box["connected"],
        "connected_at": box.get("connected_at"),
        "last_used_at": box.get("last_used_at"),
        "preferences": box.get("preferences", {}),
        "counts": box["counts"],
    }


SYNC_MAX_RECORDS = 200
SYNC_MAX_RECORD_BYTES = 64 * 1024
SYNC_MAX_REQUEST_BYTES = 1024 * 1024


def sync_kind(kind: str, app: str = "") -> str:
    if kind not in repository.SYNC_TYPES:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown sync type.")
    if app:
        try:
            allowed = app_policy.allows_sync_type(app, kind)
        except KeyError:
            allowed = False
        if not allowed:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                f"{app} does not keep {kind} in the account.",
            )
    return kind


def sync_enabled_or_refuse(user_id: str, app: str, kind: str) -> None:
    if not repository.sync_type_enabled(user_id, app, kind):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            f"Sync for {kind} is switched off for this account.",
        )


@app.get("/api/v1/app/sync/status")
def app_sync_status(
    request: Request,
    session: Annotated[tuple[str, str, str], Depends(app_session)],
) -> dict[str, Any]:
    user_id, app, _session_id = session
    enforce_app_rate_limit(request, user_id, app, write=False)
    settings = repository.sync_settings(user_id, app)
    return {
        "types": [
            {
                "type": kind,
                "enabled": settings[kind]["enabled"],
                "count": settings[kind]["count"],
                "last_update": settings[kind]["last_update"],
            }
            for kind in repository.SYNC_TYPES
        ]
    }


@app.put("/api/v1/app/sync/{kind}")
def app_sync_toggle(
    kind: str,
    payload: SyncToggle,
    request: Request,
    session: Annotated[tuple[str, str, str], Depends(app_session)],
) -> dict[str, Any]:
    user_id, app, _session_id = session
    enforce_app_rate_limit(request, user_id, app, write=True)
    return repository.set_sync_type(user_id, app, sync_kind(kind, app), payload.enabled)


@app.get("/api/v1/app/sync/{kind}")
def app_sync_pull(
    kind: str,
    request: Request,
    session: Annotated[tuple[str, str, str], Depends(app_session)],
    since: Annotated[str | None, Query(max_length=64)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> dict[str, Any]:
    user_id, app, _session_id = session
    enforce_app_rate_limit(request, user_id, app, write=False)
    kind = sync_kind(kind, app)
    sync_enabled_or_refuse(user_id, app, kind)
    records, cursor, has_more = repository.sync_changes(user_id, app, kind, since=since, limit=limit)
    return {"type": kind, "records": records, "cursor": cursor, "has_more": has_more}


@app.post("/api/v1/app/sync/{kind}")
def app_sync_push(
    kind: str,
    payload: SyncBatch,
    request: Request,
    session: Annotated[tuple[str, str, str], Depends(app_session)],
) -> dict[str, Any]:
    user_id, app, _session_id = session
    enforce_app_rate_limit(request, user_id, app, write=True)
    kind = sync_kind(kind, app)
    sync_enabled_or_refuse(user_id, app, kind)
    if len(payload.records) > SYNC_MAX_RECORDS:
        raise HTTPException(
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            f"Send at most {SYNC_MAX_RECORDS} records in one request.",
        )
    total = 0
    records: list[dict[str, Any]] = []
    for record in payload.records:
        body = json.dumps(record.payload, separators=(",", ":"), default=str)
        size = len(body.encode("utf-8"))
        if size > SYNC_MAX_RECORD_BYTES:
            raise HTTPException(
                status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                f"Record {record.id} is larger than {SYNC_MAX_RECORD_BYTES} bytes.",
            )
        total += size
        records.append(record.model_dump())
    if total > SYNC_MAX_REQUEST_BYTES:
        raise HTTPException(
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            "That batch is too large. Send fewer records.",
        )
    conflicts, cursor = repository.sync_put(user_id, app, kind, records)
    return {
        "type": kind,
        "accepted": len(records) - len(conflicts),
        "conflicts": conflicts,
        "cursor": cursor,
    }


@app.delete("/api/v1/app/sync/{kind}")
def app_sync_delete(
    kind: str,
    request: Request,
    session: Annotated[tuple[str, str, str], Depends(app_session)],
) -> dict[str, Any]:
    user_id, app, _session_id = session
    enforce_app_rate_limit(request, user_id, app, write=True)
    kind = sync_kind(kind, app)
    removed = repository.sync_delete_type(user_id, app, kind)
    return {"type": kind, "deleted": removed}


@app.patch("/api/v1/app/preferences")
def app_preferences(
    payload: AppPreferencesUpdate,
    request: Request,
    session: Annotated[tuple[str, str, str], Depends(app_session)],
) -> dict[str, Any]:
    user_id, app, _session_id = session
    enforce_app_rate_limit(request, user_id, app, write=True)
    return repository.update_app_preferences(user_id, app, payload.preferences)


@app.get("/api/v1/app/saved")
def app_saved(
    request: Request,
    session: Annotated[tuple[str, str, str], Depends(app_session)],
    limit: int = 50,
    cursor: str | None = None,
) -> dict[str, Any]:
    user_id, app, _session_id = session
    enforce_app_rate_limit(request, user_id, app, write=False)
    return repository.list_app_saved(user_id, app, limit=limit, cursor=cursor)


@app.post("/api/v1/app/saved", status_code=201)
def app_add_saved(
    payload: AppSavedCreate,
    request: Request,
    session: Annotated[tuple[str, str, str], Depends(app_session)],
) -> dict[str, Any]:
    user_id, app, _session_id = session
    enforce_app_rate_limit(request, user_id, app, write=True)
    return repository.add_app_saved(user_id, app, payload.title, payload.url)


@app.delete("/api/v1/app/saved/{item_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def app_delete_saved(
    item_id: str,
    request: Request,
    session: Annotated[tuple[str, str, str], Depends(app_session)],
) -> Response:
    user_id, app, _session_id = session
    enforce_app_rate_limit(request, user_id, app, write=True)
    repository.delete_app_saved(user_id, app, item_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get("/api/v1/app/history")
def app_history(
    request: Request,
    session: Annotated[tuple[str, str, str], Depends(app_session)],
    limit: int = 50,
    cursor: str | None = None,
) -> dict[str, Any]:
    user_id, app, _session_id = session
    enforce_app_rate_limit(request, user_id, app, write=False)
    return repository.list_app_history(user_id, app, limit=limit, cursor=cursor)


@app.post("/api/v1/app/history", status_code=202)
def app_add_history(
    payload: AppHistoryBatch,
    request: Request,
    session: Annotated[tuple[str, str, str], Depends(app_session)],
) -> dict[str, Any]:
    user_id, app, _session_id = session
    enforce_app_rate_limit(request, user_id, app, write=True)
    return repository.add_app_history(user_id, app, [entry.model_dump() for entry in payload.entries])


@app.delete("/api/v1/app/history")
def app_clear_history(
    request: Request,
    session: Annotated[tuple[str, str, str], Depends(app_session)],
) -> dict[str, Any]:
    user_id, app, _session_id = session
    enforce_app_rate_limit(request, user_id, app, write=True)
    return repository.clear_app_history(user_id, app)


@app.delete("/api/v1/app/data")
def app_clear_data(
    request: Request,
    session: Annotated[tuple[str, str, str], Depends(app_session)],
) -> dict[str, Any]:
    user_id, app, _session_id = session
    enforce_app_rate_limit(request, user_id, app, write=True)
    return repository.clear_app_data(user_id, app)


@app.post("/api/v1/app/logout", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def app_logout(
    session: Annotated[tuple[str, str, str], Depends(app_session)],
) -> Response:
    user_id, app, session_id = session
    repository.revoke_app_sessions(user_id, app, session_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# How long to wait before asking a silent app again: a minute, five, fifteen, thirty, then hourly.
DELETION_RETRY_SECONDS = (60, 300, 900, 1800, 3600)


def run_deletion_retries(now: int | None = None) -> dict[str, Any]:
    """Ask the apps again for every account whose deletion is still waiting on one."""
    now = int(time.time()) if now is None else now
    checked = finished = waiting = 0
    for entry in repository.due_deletions(now):
        user_id = str(entry.get("SK") or "")
        if not user_id:
            continue
        checked += 1
        deletion = repository.deletion_pending(user_id) or {}
        apps = list(deletion.get("apps") or entry.get("apps") or [])
        attempts = int(deletion.get("attempts") or entry.get("attempts") or 0) + 1
        try:
            profile = repository.get_profile(user_id)
        except NotFoundError:
            repository.drop_deletion_queue(user_id)
            continue
        address = str(profile.get("eyemail_id") or user_id)
        remaining = [app_key for app_key in apps if not app_hooks.account_deleted(address, app=app_key)]
        if not remaining:
            repository.finish_account_deletion(user_id)
            finished += 1
            continue
        delay = DELETION_RETRY_SECONDS[min(attempts, len(DELETION_RETRY_SECONDS)) - 1]
        repository.set_deletion_pending_apps(
            user_id, remaining, attempts=attempts, next_try_at=now + delay
        )
        waiting += 1
        if attempts >= 3:
            logger.warning("Account %s is still waiting on %s after %s tries.", user_id, remaining, attempts)
    return {"checked": checked, "finished": finished, "waiting": waiting}


@app.post("/api/v1/internal/delete-retry")
def internal_delete_retry(kind_and_app: Annotated[tuple[str, str], Depends(internal_app)]) -> dict[str, Any]:
    """Called by the timer: ask again for every account still waiting on an app."""
    return run_deletion_retries()


@app.post("/api/v1/internal/delete-retry/due")
def internal_delete_retry_due(kind_and_app: Annotated[tuple[str, str], Depends(internal_app)]) -> dict[str, Any]:
    return {"due": len(repository.due_deletions(int(time.time())))}


_lambda_handler = Mangum(app, lifespan="off")


def handler(event: Any, context: Any) -> Any:
    """The Lambda entry: a timer event runs the retries, everything else is an HTTP call."""
    if isinstance(event, dict) and str(event.get("source", "")).startswith("aws."):
        return run_deletion_retries()
    return _lambda_handler(event, context)
