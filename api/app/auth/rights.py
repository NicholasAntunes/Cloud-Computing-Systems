"""Rights (docs/PLAN.md §5): the rules and the dependencies that enforce them.

The rules are pure functions, so they are easy to test and are the only place
that decides who may do what:

* ``permissions_for`` — a user's ``Permissions`` on one file: what ``require()``
  checks and what the File JSON returns, so the UI and the server can't disagree.
* ``capabilities_for`` — what a user may do globally (upload, admin pages): the
  ``capabilities`` of the User JSON and what ``require_write`` / ``require_admin``
  check.

The dependencies (docs/API.md "Auth dependencies") only load the data and apply
these rules. Until the rights rules land (after presentation 2),
``permissions_for`` is a stub that allows everything, as in Phase 1.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum

from fastapi import Request
from pydantic import BaseModel
from sqlalchemy import select

from app.errors import ApiError
from app.models import File, FilePermission, User

from .users import CurrentUser


class Right(StrEnum):
    """The rights of docs/PLAN.md §5. READ and UPDATE are per file, WRITE is global."""

    READ = "READ"  # see the file, its versions, download any version
    WRITE = "WRITE"  # upload new files
    UPDATE = "UPDATE"  # upload a new version, restore an older one


class Permissions(BaseModel):
    """What the current user may do with one file: ``permissions`` in the File JSON."""

    can_read: bool
    can_update: bool
    can_share: bool
    can_delete: bool


class Capabilities(BaseModel):
    """What a user may do outside any one file: ``capabilities`` in the User JSON."""

    upload: bool
    manage_users: bool
    view_logbook: bool


@dataclass(frozen=True)
class FileAccess:
    """What ``require()`` hands the route, so the route doesn't load the file again.

    ``user`` and ``file`` are detached and fully loaded: read their fields, use
    their IDs. ``permissions`` is the object the File JSON returns.
    """

    user: User
    file: File
    permissions: Permissions


def permissions_for(user: User, file: File, grant: FilePermission | None) -> Permissions:
    """The rights ``user`` has on ``file``; ``grant`` is the user's ``file_permissions`` row.

    Pure: reads its arguments only, no database, no request.

    Stub: every permission is ``True``, as in Phase 1. The real rules (owner,
    role and ``grant``, docs/PLAN.md §5) replace this body; its callers don't
    change.
    """
    return Permissions(can_read=True, can_update=True, can_share=True, can_delete=True)


def capabilities_for(user: User) -> Capabilities:
    """What ``user`` may do globally, from the role (docs/PLAN.md §5).

    ``user`` and ``admin`` may upload; a ``viewer`` only reads files shared with
    them. Only an ``admin`` manages users and views the LogBook. Pure, like
    ``permissions_for``.
    """
    is_admin = user.role == "admin"
    return Capabilities(
        upload=user.role in ("user", "admin"), manage_users=is_admin, view_logbook=is_admin
    )


def require(right: Right) -> Callable[..., Awaitable[FileAccess]]:
    """Dependency for a route with a ``{file_id}`` path parameter (the name matters).

    Use it as ``access: Annotated[FileAccess, Depends(require(Right.READ))]``. The
    file is loaded in its own short session, like ``current_user``, so no
    database connection stays open while the route streams a file.

    The dependency raises:
        ApiError: 404 ``NOT_FOUND`` if the file doesn't exist, is deleted or the
            user may not read it (we don't reveal that it exists); 403
            ``FORBIDDEN`` if the user may read it but lacks ``right``.

    Raises:
        ValueError: ``right`` isn't ``Right.READ`` or ``Right.UPDATE`` (when the
            route is defined). WRITE isn't about one file: use ``require_write``.
    """
    wanted = Right(right)
    if wanted is Right.WRITE:
        raise ValueError("require() takes Right.READ or Right.UPDATE; use require_write.")

    async def file_access(request: Request, file_id: uuid.UUID, user: CurrentUser) -> FileAccess:
        async with request.app.state.sessionmaker() as session:
            row = (
                await session.execute(
                    select(File, FilePermission)
                    .outerjoin(
                        FilePermission,
                        (FilePermission.file_id == File.id) & (FilePermission.user_id == user.id),
                    )
                    .where(File.id == file_id, File.deleted_at.is_(None))
                )
            ).one_or_none()
        if row is None:
            raise ApiError(404, "NOT_FOUND", "File not found.")
        permissions = permissions_for(user, row.File, row.FilePermission)
        if not permissions.can_read:
            raise ApiError(404, "NOT_FOUND", "File not found.")
        if wanted is Right.UPDATE and not permissions.can_update:
            raise ApiError(403, "FORBIDDEN", "You may not change this file.")
        return FileAccess(user=user, file=row.File, permissions=permissions)

    return file_access


async def require_write(user: CurrentUser) -> User:
    """Dependency for ``POST /api/files``: the user, if they may upload new files.

    Raises:
        ApiError: 403 ``FORBIDDEN`` for a ``viewer``.
    """
    if not capabilities_for(user).upload:
        raise ApiError(403, "FORBIDDEN", "You may not upload files.")
    return user


async def require_admin(user: CurrentUser) -> User:
    """Dependency for ``/api/users…`` and ``/api/logbook…``: the user, if an admin.

    Raises:
        ApiError: 403 ``FORBIDDEN`` for anyone else.
    """
    if user.role != "admin":
        raise ApiError(403, "FORBIDDEN", "Only an admin may do this.")
    return user
