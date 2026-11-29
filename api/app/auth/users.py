"""The first admin account and the ``current_user`` dependency (the Bearer token)."""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.errors import ApiError
from app.models import User

from .passwords import hash_password
from .tokens import InvalidAccessToken, decode_access_token

logger = logging.getLogger(__name__)

# One message for an invalid token, an expired one and a deactivated user: the
# client refreshes once, and if that fails too, shows the login page. Refresh
# answers its own 401 with it too.
SESSION_EXPIRED = "Your session has expired. Please log in again."


async def ensure_admin(sessionmaker: async_sessionmaker[AsyncSession], settings: Settings) -> None:
    """Create the admin from ``ADMIN_*`` if the ``users`` table is empty.

    Runs at every startup. As soon as any user exists it does nothing, so a
    restart never adds a second admin or resets a password, even if ``ADMIN_*``
    changed. ``ON CONFLICT DO NOTHING`` covers two API instances starting at once.

    Raises:
        sqlalchemy.exc.SQLAlchemyError: the database can't be reached or the tables
            don't exist yet (run ``alembic upgrade head``).
    """
    async with sessionmaker() as session, session.begin():
        if await session.scalar(select(User.id).limit(1)) is not None:
            return
        password_hash = await hash_password(settings.admin_password.get_secret_value())
        created = await session.scalar(
            insert(User)
            .values(
                username=settings.admin_username,
                email=settings.admin_email,
                password_hash=password_hash,
                role="admin",
                is_active=True,
            )
            .on_conflict_do_nothing(index_elements=[User.username])
            .returning(User.id)
        )
    if created is not None:
        logger.info("Created the admin user %r", settings.admin_username)


# Reads ``Authorization: Bearer <token>``. As a dependency of ``current_user`` it
# puts the scheme in the OpenAPI spec, so Swagger shows an Authorize button.
# ``auto_error=False``: a missing token reaches ``current_user`` as ``None``, so
# the answer is our own 401 ``NOT_AUTHENTICATED``, not FastAPI's.
bearer_scheme = HTTPBearer(
    auto_error=False,
    description="The `access_token` from `POST /api/auth/login` or `/api/auth/refresh`.",
)


async def current_user(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> User:
    """FastAPI dependency: the user making the request, from the access token.

    The user is reloaded from the database on every request, so a deactivation
    takes effect at once, not when the 15-minute token expires. A deactivated or
    unknown user gets the same answer as an invalid token.

    The lookup uses its own short session rather than the request's
    ``get_session``. Otherwise the request's transaction, and a pooled database
    connection, would stay open while an upload streams to Blob Storage. The
    returned ``User`` is detached but fully loaded: read its fields and use
    ``user.id`` for foreign keys. It is also stored in ``request.state.user``, so
    the error handlers know whose failure to record in the LogBook. A request
    refused here never sets it, so its ``401`` writes no LogBook entry.

    Raises:
        ApiError: 401 ``NOT_AUTHENTICATED`` if there is no Bearer token; 401
            ``TOKEN_EXPIRED`` if the token is invalid or expired, or its user
            doesn't exist or is deactivated.
    """
    if credentials is None:
        raise ApiError(401, "NOT_AUTHENTICATED", "Please log in.")
    try:
        user_id = decode_access_token(credentials.credentials, request.app.state.settings)
    except InvalidAccessToken:
        raise ApiError(401, "TOKEN_EXPIRED", SESSION_EXPIRED) from None
    async with request.app.state.sessionmaker() as session:
        user = await session.scalar(
            select(User).where(User.id == user_id, User.is_active.is_(True))
        )
    if user is None:
        raise ApiError(401, "TOKEN_EXPIRED", SESSION_EXPIRED)
    request.state.user = user
    return user


# The parameter type for "the user making the request": ``user: CurrentUser``.
CurrentUser = Annotated[User, Depends(current_user)]
