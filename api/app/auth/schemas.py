"""Bodies of the auth and user endpoints: the User object of docs/API.md and login."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, SecretStr

from app.models import User
from app.schemas import UtcDateTime

from .rights import Capabilities, capabilities_for


class UserOut(BaseModel):
    """A user as login, refresh, ``GET /api/auth/me`` and the user endpoints return it.

    Never carries ``password_hash``. Build it with ``UserOut.from_user(user)``, so
    ``capabilities`` always come from ``capabilities_for``.
    """

    id: int
    username: str
    email: str
    role: Literal["viewer", "user", "admin"]  # app.models.ROLES
    is_active: bool
    created_at: UtcDateTime
    capabilities: Capabilities

    @classmethod
    def from_user(cls, user: User) -> UserOut:
        """The User JSON of ``user``, with its capabilities worked out from its role."""
        return cls(
            id=user.id,
            username=user.username,
            email=user.email,
            role=user.role,
            is_active=user.is_active,
            created_at=user.created_at,
            capabilities=capabilities_for(user),
        )


class LoginRequest(BaseModel):
    """Body of ``POST /api/auth/login``.

    No length or format rules on purpose: every string reaches the login code,
    which answers ``401 INVALID_CREDENTIALS`` and writes ``LOGIN_FAILED``. A
    missing or non-string field is ``400 VALIDATION_ERROR``, also with
    ``LOGIN_FAILED``.
    ``password`` is a ``SecretStr``, so it never shows up in a log or traceback.
    """

    username: str
    password: SecretStr


class TokenOut(BaseModel):
    """Body of login and refresh: the access token and the logged-in user."""

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int  # seconds until the access token expires
    user: UserOut
