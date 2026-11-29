"""Access and refresh tokens (docs/PLAN.md §5, docs/API.md "Tokens").

* **Access token:** a JWT signed with HS256 and ``JWT_SECRET``, with the claims
  ``sub`` (the user ID, as a string), ``iat`` and ``exp``
  (``ACCESS_TOKEN_MINUTES``). It is never stored: a valid signature and an
  ``exp`` in the future are what make it valid. Decoding accepts HS256 only, so
  a token with ``"alg": "none"`` or another algorithm is refused.
* **Refresh token:** ``secrets.token_urlsafe(32)`` (256 random bits), sent to the
  browser in an HttpOnly cookie. The database keeps only its SHA-256 hash
  (``refresh_tokens.token_hash``), so a leaked table can't be used to log in.
  A slow hash like Argon2 would add nothing: a random 256-bit value can't be
  brute-forced from its hash, unlike a password. Refresh rotates it: the token
  presented is revoked and a new one issued, in one transaction
  (``lock_refresh_token``). Logout revokes it (``revoke_refresh_token``).
  A revoked token presented to refresh again means a copy exists (a stolen
  cookie, or a second tab with the same one), and the server can't tell whose:
  every token of that user is revoked (``revoke_all_refresh_tokens``).
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta

import jwt
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import RefreshToken, User

# The only algorithm tokens are signed with, and the only one decoding accepts.
_ALGORITHM = "HS256"
_REQUIRED_CLAIMS = ["sub", "iat", "exp"]

# Random bytes in a refresh token: 32 bytes = 256 bits, 43 URL-safe characters.
_REFRESH_TOKEN_BYTES = 32


class InvalidAccessToken(Exception):
    """The access token is malformed, wrongly signed, expired or lacks a claim."""


def create_access_token(user: User, settings: Settings) -> str:
    """A signed access token for ``user``, valid for ``ACCESS_TOKEN_MINUTES``."""
    now = datetime.now(UTC)
    claims = {
        "sub": str(user.id),
        "iat": now,
        "exp": now + timedelta(minutes=settings.access_token_minutes),
    }
    return jwt.encode(claims, settings.jwt_secret.get_secret_value(), algorithm=_ALGORITHM)


def decode_access_token(token: str, settings: Settings) -> int:
    """The user ID in ``token``, after checking its signature, algorithm and expiry.

    Only says the token is genuine and current; whether the user still exists and
    is active is for the caller to check in the database.

    Raises:
        InvalidAccessToken: the token isn't a JWT, isn't signed with HS256 and
            ``JWT_SECRET``, has expired, or lacks ``sub``, ``iat`` or ``exp``.
    """
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[_ALGORITHM],
            options={"require": _REQUIRED_CLAIMS},
        )
        return int(claims["sub"])
    except (jwt.PyJWTError, ValueError) as exc:
        raise InvalidAccessToken(str(exc)) from exc


def hash_refresh_token(token: str) -> str:
    """The SHA-256 of ``token`` as 64 hex characters: what ``token_hash`` holds."""
    return hashlib.sha256(token.encode()).hexdigest()


def issue_refresh_token(session: AsyncSession, user: User, settings: Settings) -> str:
    """Add a new refresh token for ``user`` to ``session`` and return the token.

    Call it inside the caller's ``async with session.begin():``; that commit
    writes the row, together with what it belongs to (login: the ``LOGIN``
    entry). Only the hash is stored; the token itself goes into the cookie and
    nowhere else. ``expires_at`` is ``now() + REFRESH_TOKEN_DAYS`` on the
    database clock, like ``issued_at``.
    """
    token = secrets.token_urlsafe(_REFRESH_TOKEN_BYTES)
    session.add(
        RefreshToken(
            user_id=user.id,
            token_hash=hash_refresh_token(token),
            expires_at=func.now() + timedelta(days=settings.refresh_token_days),
        )
    )
    return token


async def lock_refresh_token(session: AsyncSession, token: str) -> RefreshToken | None:
    """The stored row of ``token``, locked until the transaction ends; ``None`` if unknown.

    Call it inside the caller's ``async with session.begin():``. The row is read
    with ``SELECT ... FOR UPDATE``: a second refresh with the same token waits
    here until the first one commits, and then reads the row as revoked, so each
    token is rotated at most once. Revoked and expired rows are returned too
    (``refresh_token_usable`` tells them apart), so the caller can see a revoked
    token presented again.
    """
    return await session.scalar(
        select(RefreshToken)
        .where(RefreshToken.token_hash == hash_refresh_token(token))
        .with_for_update()
    )


def refresh_token_usable(stored: RefreshToken) -> bool:
    """Whether ``stored`` may still be used: not revoked and not expired."""
    return stored.revoked_at is None and stored.expires_at > datetime.now(UTC)


async def revoke_refresh_token(session: AsyncSession, token: str, user: User) -> None:
    """Revoke ``token`` if it is one of ``user``'s refresh tokens and still unrevoked.

    Call it inside the caller's ``async with session.begin():`` (logout: with
    the ``LOGOUT`` entry). An unknown, already revoked or other user's token is
    left as it is, without an error: logging out twice is not a failure.
    """
    await session.execute(
        update(RefreshToken)
        .where(
            RefreshToken.token_hash == hash_refresh_token(token),
            RefreshToken.user_id == user.id,
            RefreshToken.revoked_at.is_(None),
        )
        .values(revoked_at=func.now())
    )


async def revoke_all_refresh_tokens(session: AsyncSession, user_id: int) -> int:
    """Revoke every unrevoked refresh token of ``user_id``; return how many.

    Reuse detection (docs/API.md "Refresh"): refresh calls it when a revoked
    token is presented again, in a transaction of its own that holds no other
    lock. It is a single ``UPDATE``, the statement B's deactivation runs, and
    locks only ``refresh_tokens`` rows, never the ``users`` row. So it can't
    deadlock: a refresh holds at most its own token row and waits for no other
    token row, and two copies of this statement lock the rows they share in the
    same order (the same plan scans them in heap order). Were a deadlock still
    to happen, PostgreSQL would abort one transaction after ``deadlock_timeout``
    (a ``500``, not a hang).

    A refresh with another token of the user that commits while this statement
    runs keeps its new token (the statement's snapshot is older than that row).
    """
    result = await session.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=func.now())
    )
    return result.rowcount
