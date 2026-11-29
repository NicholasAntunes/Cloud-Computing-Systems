"""The ``/api/auth`` endpoints (docs/API.md "Authentication"): login, refresh, logout, me.

Login writes its own LogBook entries (docs/API.md "Who writes what"): ``LOGIN``
in the same transaction as the new refresh token, ``LOGIN_FAILED`` with
``log_failure`` before answering ``401``, or ``400`` for a malformed body. It
declares no ``logged()`` action and never sets ``request.state.user``, so the
error handlers add no second entry. Logout is an ordinary logged route:
``logged(Action.LOGOUT)``, ``log_event`` in the transaction that revokes the
token, failures from the error handlers. Refresh and ``me`` write nothing: they
have no action in the LogBook. A refresh token presented again after it was
revoked (reuse) goes to the server log instead, as a warning.
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db import get_session
from app.errors import ApiError
from app.logbook import Action, log_event, log_failure, logged
from app.models import User

from .passwords import verify_password
from .schemas import LoginRequest, TokenOut, UserOut
from .tokens import (
    create_access_token,
    issue_refresh_token,
    lock_refresh_token,
    refresh_token_usable,
    revoke_all_refresh_tokens,
    revoke_refresh_token,
)
from .users import SESSION_EXPIRED, CurrentUser

logger = logging.getLogger(__name__)

DbSession = Annotated[AsyncSession, Depends(get_session)]

router = APIRouter(prefix="/api/auth", tags=["auth"])

# The refresh cookie: sent by the browser to /api/auth/* only (refresh, logout).
REFRESH_COOKIE = "refresh_token"
_REFRESH_COOKIE_PATH = "/api/auth"

# One message for every failed login, so the answer doesn't reveal whether the
# username exists or the account is deactivated.
_INVALID_CREDENTIALS = "Wrong username or password."

# The body is read by ``_read_login``, not by FastAPI; this shows it in Swagger.
_LOGIN_BODY_DOC = {
    "requestBody": {
        "required": True,
        "content": {"application/json": {"schema": LoginRequest.model_json_schema()}},
    }
}


@router.post("/login", openapi_extra=_LOGIN_BODY_DOC)
async def login(request: Request, response: Response, session: DbSession) -> TokenOut:
    """Log in: an access token in the body, a refresh token in an HttpOnly cookie.

    The username is matched in lower case. An unknown username, a wrong password
    and a deactivated account all get the same answer, after the same Argon2
    work, and each writes ``LOGIN_FAILED``. So does a username PostgreSQL can't
    store (no user can have it): it is never looked up, and the entry's
    ``username`` is ``None``.

    Raises:
        ApiError: 401 ``INVALID_CREDENTIALS`` for every failed login.
        RequestValidationError: the body is malformed (see ``_read_login``).
    """
    settings: Settings = request.app.state.settings
    body = await _read_login(request)
    username = _storable(body.username.lower())
    user = None
    if username is not None:
        async with session.begin():
            user = await session.scalar(select(User).where(User.username == username))
    # Outside any transaction: Argon2 takes about 100 ms and needs no connection.
    password_ok = await verify_password(
        body.password.get_secret_value(), user.password_hash if user is not None else None
    )
    if user is None or not password_ok or not user.is_active:
        await log_failure(
            request, Action.LOGIN_FAILED, "INVALID_CREDENTIALS", user=user, username=username
        )
        raise ApiError(401, "INVALID_CREDENTIALS", _INVALID_CREDENTIALS)
    async with session.begin():
        refresh_token = issue_refresh_token(session, user, settings)
        await log_event(session, request, Action.LOGIN, user)
    _set_refresh_cookie(response, refresh_token, settings)
    return _token_out(user, settings)


@router.post("/refresh")
async def refresh(request: Request, response: Response, session: DbSession) -> TokenOut:
    """New tokens for the refresh cookie, which is rotated (docs/API.md "Refresh").

    Needs no access token: it is how the client gets one after a reload or once
    it has expired. One transaction locks the cookie's row (``FOR UPDATE``),
    revokes it and adds the new token, so of two refreshes with the same cookie
    only the first succeeds. The cookie is read from ``request.cookies``, not a
    ``Cookie()`` parameter, so Swagger shows no cookie field (browsers send it
    themselves).

    Reuse detection: a revoked token (by a refresh, a logout or a deactivation,
    whether or not it has expired since) presented again means a copy of the
    cookie exists, and the server can't tell whether the attacker or the user
    holds it. So every token of that user is revoked, in a second transaction
    that commits before the ``401``. An expired token that was never revoked is
    not reuse (the user stayed away too long): that refusal changes nothing.

    Raises:
        ApiError: 401 ``NOT_AUTHENTICATED`` without a refresh cookie; 401
            ``TOKEN_EXPIRED`` if the token is unknown, revoked or expired, or
            its user is deactivated.
    """
    settings: Settings = request.app.state.settings
    token = request.cookies.get(REFRESH_COOKIE)
    if not token:
        raise ApiError(401, "NOT_AUTHENTICATED", "Please log in.")
    user = None
    reused = None
    async with session.begin():
        stored = await lock_refresh_token(session, token)
        if stored is not None and stored.revoked_at is not None:
            reused = stored
        elif stored is not None and refresh_token_usable(stored):
            # Checked here too: deactivation revokes the user's tokens, but a
            # token issued by a refresh running at that same moment escapes it.
            user = await session.scalar(
                select(User).where(User.id == stored.user_id, User.is_active.is_(True))
            )
        if user is not None:
            stored.revoked_at = func.now()
            new_token = issue_refresh_token(session, user, settings)
    if reused is not None:
        # Its own transaction, committed before the 401 is raised, so the
        # refusal can't roll it back. It starts once the row lock above is
        # released, holding no lock (see ``revoke_all_refresh_tokens``).
        async with session.begin():
            revoked = await revoke_all_refresh_tokens(session, reused.user_id)
        # The row ID only: never the token or its hash.
        logger.warning(
            "Revoked refresh token %d of user %d presented again from %s; "
            "revoked the user's %d other refresh token(s)",
            reused.id,
            reused.user_id,
            request.client.host if request.client else None,
            revoked,
        )
    if user is None:
        raise ApiError(401, "TOKEN_EXPIRED", SESSION_EXPIRED)
    _set_refresh_cookie(response, new_token, settings)
    return _token_out(user, settings)


@router.post("/logout", status_code=204, dependencies=[logged(Action.LOGOUT)])
async def logout(
    request: Request, response: Response, user: CurrentUser, session: DbSession
) -> None:
    """Log out: revoke the refresh cookie's token, clear the cookie, ``204``.

    Needs the access token like every other route, so the ``LOGOUT`` entry knows
    the user; it is written in the same transaction as the revocation. Without a
    cookie, or with one already revoked, there is nothing to revoke and the
    answer is still ``204`` with the entry. Only this session ends: the user's
    other refresh tokens (other devices) stay valid, and the access token works
    until it expires (``ACCESS_TOKEN_MINUTES``).

    Raises:
        ApiError: 401 ``NOT_AUTHENTICATED`` or ``TOKEN_EXPIRED`` (``current_user``).
    """
    token = request.cookies.get(REFRESH_COOKIE)
    async with session.begin():
        if token:
            await revoke_refresh_token(session, token, user)
        await log_event(session, request, Action.LOGOUT, user)
    _clear_refresh_cookie(response)


@router.get("/me")
async def me(user: CurrentUser) -> UserOut:
    """The logged-in user, as login returns it (docs/API.md "Current user").

    Raises:
        ApiError: 401 ``NOT_AUTHENTICATED`` or ``TOKEN_EXPIRED`` (``current_user``).
    """
    return UserOut.from_user(user)


async def _read_login(request: Request) -> LoginRequest:
    """The login body; for a malformed one, ``LOGIN_FAILED`` and then ``400``.

    Read here rather than by FastAPI, whose ``400`` would reach the error
    handlers without an entry: login always writes ``LOGIN`` or ``LOGIN_FAILED``
    (docs/API.md "LogEntry"). The entry keeps the typed username, in lower case,
    if there is one PostgreSQL can store. Like FastAPI, only a JSON content type
    is read as JSON, so a cross-site HTML form (``text/plain``) can't log in.

    Raises:
        RequestValidationError: the body can't be read as JSON (not JSON, not
            UTF-8, nested too deeply), or ``username`` or ``password`` is
            missing or not a string; answered ``400`` ``VALIDATION_ERROR``.
    """
    data = None
    if _is_json(request.headers.get("content-type", "")):
        try:
            data = await request.json()
        # Any error reading or parsing the body is the client's: not JSON or
        # not UTF-8 (ValueError), nested too deeply (RecursionError). FastAPI
        # answers 400 to all of them too (fastapi/routing.py).
        except Exception:
            data = None
    try:
        return LoginRequest.model_validate(data)
    except ValidationError as exc:
        typed = data.get("username") if isinstance(data, dict) else None
        await log_failure(
            request,
            Action.LOGIN_FAILED,
            "VALIDATION_ERROR",
            username=_storable(typed.lower()) if isinstance(typed, str) else None,
        )
        errors = [{**err, "loc": ("body", *err["loc"])} for err in exc.errors()]
        raise RequestValidationError(errors, body=data) from None


def _is_json(content_type: str) -> bool:
    """Whether ``content_type`` is ``application/json`` or ``application/*+json``."""
    media_type = content_type.split(";", 1)[0].strip().lower()
    return media_type == "application/json" or (
        media_type.startswith("application/") and media_type.endswith("+json")
    )


def _storable(text: str) -> str | None:
    """``text`` if PostgreSQL can store it as it is, otherwise ``None``.

    PostgreSQL text can't hold NUL (``\\x00``), and UTF-8 can't encode an unpaired
    surrogate, which JSON can carry (``"\\ud800"``).
    """
    if "\x00" in text:
        return None
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return text


def _token_out(user: User, settings: Settings) -> TokenOut:
    """The body of login and refresh: a new access token for ``user`` and the user."""
    return TokenOut(
        access_token=create_access_token(user, settings),
        expires_in=settings.access_token_minutes * 60,
        user=UserOut.from_user(user),
    )


def _set_refresh_cookie(response: Response, token: str, settings: Settings) -> None:
    """Put ``token`` in the refresh cookie (docs/API.md "Login").

    ``HttpOnly``: page scripts can't read it, so XSS can't steal it. ``Secure``:
    HTTPS only. ``SameSite=Strict``: never sent on requests from other sites
    (CSRF). ``Path=/api/auth``: not sent with every file request.
    """
    response.set_cookie(
        REFRESH_COOKIE,
        token,
        max_age=settings.refresh_token_days * 24 * 60 * 60,
        path=_REFRESH_COOKIE_PATH,
        secure=True,
        httponly=True,
        samesite="strict",
    )


def _clear_refresh_cookie(response: Response) -> None:
    """Tell the browser to drop the refresh cookie (``Max-Age=0``, same ``Path``)."""
    response.delete_cookie(
        REFRESH_COOKIE,
        path=_REFRESH_COOKIE_PATH,
        secure=True,
        httponly=True,
        samesite="strict",
    )
