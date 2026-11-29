"""Response bodies of the file endpoints: the File object of docs/API.md.

``Permissions`` is defined with the rules that fill it, in ``app.auth.rights``.
"""

from __future__ import annotations

import uuid

from pydantic import BaseModel

from app.auth import Permissions
from app.schemas import UtcDateTime


class UserRef(BaseModel):
    id: int
    username: str


class FileOut(BaseModel):
    """A file with its current version.

    ``size_bytes``, ``updated_at`` and ``updated_by`` describe the current version
    (``file_versions.size_bytes`` / ``uploaded_at`` / ``uploaded_by``).
    """

    id: uuid.UUID
    name: str
    content_type: str
    size_bytes: int
    current_version: int
    created_at: UtcDateTime
    updated_at: UtcDateTime
    owner: UserRef
    updated_by: UserRef
    permissions: Permissions


class FileList(BaseModel):
    items: list[FileOut]
    total: int
