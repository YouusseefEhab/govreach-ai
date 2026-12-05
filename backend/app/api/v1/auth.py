from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.dependencies.auth import (
    SESSION_COOKIE_NAME,
    CurrentSession,
    DatabaseSession,
    require_account_origin,
    require_csrf,
    require_login_origin,
)
from app.core.config import AuthRateLimit, settings
from app.core.mail_crypto import MailKeys, MailUnavailable, load_mail_keys
from app.schemas.auth import AccountActionConfirmation, AccountEmailRequest, AccountRequestAccepted, AuthCapabilities, LoginRequest, SessionRead, UserRead
from app.services import accounts, auth, rate_limit, security_audit
from app.services.account_mail import AccountPurpose
from app.services.auth import AuthContext, InvalidCredentials, InvalidSession, refresh_session, revoke_session, start_session


class AuthRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def handle_auth(request):
            no_store = {"Cache-Control": "no-store"}
            try:
                response = await handle(request)
            except RequestValidationError:
                raise HTTPException(422, "Invalid authentication request.", headers=no_store) from None
            except InvalidSession:
                raise HTTPException(401, "Authentication required.", headers=no_store) from None
            except accounts.InvalidAccountToken:
                raise HTTPException(400, "Invalid or expired account link.", headers=no_store) from None
            except rate_limit.RateLimitExceeded as error:
                raise HTTPException(429, "Too many attempts. Try again later.", headers={
                    **no_store, "Retry-After": str(error.retry_after),
                }) from None
            except (SQLAlchemyError, rate_limit.RateLimitUnavailable, MailUnavailable):
                raise HTTPException(503, "Authentication unavailable.", headers=no_store) from None
            except StarletteHTTPException as error:
                error.headers = {**(error.headers or {}), **no_store}
                raise
            response.headers.update(no_store)
            return response

        return handle_auth


router = APIRouter(prefix="/auth", tags=["Authentication"], route_class=AuthRoute)
_cookie_flags = {"path": "/", "secure": True, "httponly": True, "samesite": "lax"}
_account_errors = {403: {"description": "Account request not allowed"}, 415: {"description": "JSON required"},
                   429: {"description": "Too many attempts"}, 503: {"description": "Authentication unavailable"}}
_confirm_errors = {**_account_errors, 400: {"description": "Invalid or expired account link"}}
_account_origin = Depends(require_account_origin)


def get_mail_keys() -> MailKeys:
    return load_mail_keys(settings.auth_mail_keyring_file, pilot=settings.app_env == "pilot")


MailEncryption = Annotated[MailKeys, Depends(get_mail_keys)]


def _limit(db: DatabaseSession, request: Request, operation: str, email: str, policy: AuthRateLimit) -> None:
    rate_limit.enforce(db, operation, request.client.host if request.client else None, email, policy)


def _require_pilot_registration() -> None:
    if not settings.auth_registration_enabled or not settings.auth_pilot_emails:
        raise HTTPException(403, "Registration is closed.")


def _session_response(session: AuthContext, idle_until: datetime, absolute_until: datetime) -> SessionRead:
    return SessionRead(
        user=UserRead.model_validate(session.user), csrf_token=session.csrf_token,
        idle_expires_at=idle_until, absolute_expires_at=absolute_until, server_time=auth.utc_now(),
    )


@router.get("/capabilities", response_model=AuthCapabilities)
def capabilities(request: Request):
    enabled = False
    if (request.url.scheme == "https" and f"https://{request.url.netloc}" == settings.auth_trusted_origin
            and settings.auth_registration_enabled and settings.auth_pilot_emails):
        try:
            get_mail_keys()
            enabled = True
        except MailUnavailable:
            pass
    return AuthCapabilities(registration_enabled=enabled)


@router.post(
    "/login", response_model=SessionRead, dependencies=[Depends(require_login_origin)],
    description="Sign in over HTTPS. Supply the trusted Origin and X-MarketPilot-Login: 1. The response sets a session cookie.",
    responses={401: {"description": "Invalid credentials"}, 403: {"description": "Untrusted login request"},
               415: {"description": "JSON required"}, 422: {"description": "Invalid authentication request"},
               429: {"description": "Too many attempts"}, 503: {"description": "Authentication unavailable"}},
)
def login(data: LoginRequest, db: DatabaseSession, response: Response, request: Request):
    _limit(db, request, "login", data.email, settings.auth_login_limit)
    try:
        token, session = start_session(db, data.email, data.password.get_secret_value())
    except InvalidCredentials:
        db.rollback()
        security_audit.record_denial(db, "login")
        raise HTTPException(401, "Invalid email or password.") from None
    response.set_cookie(SESSION_COOKIE_NAME, token, max_age=settings.auth_absolute_timeout_seconds, **_cookie_flags)
    return _session_response(session, session.idle_expires_at, session.absolute_expires_at)


@router.get(
    "/me", response_model=SessionRead,
    description="Return the signed-in user, session-bound CSRF token, and UTC deadlines over HTTPS. "
                "Set renew_idle=false to check without extending the idle deadline.",
    responses={401: {"description": "Authentication required"}, 403: {"description": "HTTPS required"},
               503: {"description": "Authentication unavailable"}},
)
def me(session: CurrentSession, db: DatabaseSession, renew_idle: bool = True):
    idle_until, absolute_until = refresh_session(db, session, renew_idle=renew_idle)
    return _session_response(session, idle_until, absolute_until)


@router.post(
    "/logout", status_code=204,
    description="Revoke the current session and clear the cookie. Requires the trusted Origin and session-bound X-CSRF-Token.",
    responses={401: {"description": "Authentication required"}, 403: {"description": "Invalid origin or CSRF token"},
               503: {"description": "Authentication unavailable"}},
)
def logout(session: Annotated[AuthContext, Depends(require_csrf)], db: DatabaseSession):
    revoke_session(db, session)
    response = Response(status_code=204)
    response.delete_cookie(SESSION_COOKIE_NAME, **_cookie_flags)
    return response


@router.post(
    "/register", status_code=202, response_model=AccountRequestAccepted,
    dependencies=[_account_origin, Depends(_require_pilot_registration)], responses=_account_errors,
    description="Request a closed-pilot account. Eligible addresses receive a link to set a password and verify the mailbox.",
)
def register(data: AccountEmailRequest, db: DatabaseSession, request: Request, keys: MailEncryption):
    _limit(db, request, "register", data.email, settings.auth_registration_limit)
    accounts.enqueue_action(db, keys, data.email, "verify_email", registration=True)
    return AccountRequestAccepted()


def _request_link(
    data: AccountEmailRequest, db: DatabaseSession, request: Request, keys: MailKeys,
    purpose: AccountPurpose, policy: AuthRateLimit,
) -> AccountRequestAccepted:
    _limit(db, request, f"{purpose}:request", data.email, policy)
    accounts.enqueue_action(db, keys, data.email, purpose)
    return AccountRequestAccepted()


@router.post(
    "/verification/request", status_code=202, response_model=AccountRequestAccepted,
    dependencies=[_account_origin], responses=_account_errors,
)
def request_verification(
    data: AccountEmailRequest, db: DatabaseSession, request: Request, keys: MailEncryption,
):
    return _request_link(data, db, request, keys, "verify_email", settings.auth_verification_limit)


@router.post(
    "/password-reset/request", status_code=202, response_model=AccountRequestAccepted,
    dependencies=[_account_origin], responses=_account_errors,
)
def request_password_reset(
    data: AccountEmailRequest, db: DatabaseSession, request: Request, keys: MailEncryption,
):
    return _request_link(data, db, request, keys, "reset_password", settings.auth_recovery_limit)


def _confirm_link(
    data: AccountActionConfirmation, db: DatabaseSession, request: Request, purpose: AccountPurpose, policy: AuthRateLimit,
) -> Response:
    _limit(db, request, f"{purpose}:confirm", data.email, policy)
    try:
        accounts.confirm_action(db, data.email, data.token.get_secret_value(), data.password.get_secret_value(), purpose)
    except accounts.InvalidAccountToken:
        db.rollback()
        action = "recovery_confirmed" if purpose == "reset_password" else "verification_confirmed"
        security_audit.record_denial(db, action)
        raise
    return Response(status_code=204)


@router.post("/verification/confirm", status_code=204, dependencies=[_account_origin], responses=_confirm_errors)
def confirm_verification(data: AccountActionConfirmation, db: DatabaseSession, request: Request):
    return _confirm_link(data, db, request, "verify_email", settings.auth_verification_limit)


@router.post("/password-reset/confirm", status_code=204, dependencies=[_account_origin], responses=_confirm_errors)
def confirm_password_reset(data: AccountActionConfirmation, db: DatabaseSession, request: Request):
    return _confirm_link(data, db, request, "reset_password", settings.auth_recovery_limit)
