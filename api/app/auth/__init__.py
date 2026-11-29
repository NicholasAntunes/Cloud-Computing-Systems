"""Authentication and rights: login, tokens, passwords, the current user, ``require()``.

Login issues tokens and ``current_user`` reads the access token, but
``permissions_for`` still allows everything. The names are final (docs/API.md
"Auth dependencies"); the rights rules will change ``permissions_for``, and the
routes that depend on it don't change.

``app.files`` imports this package, so nothing here may import ``app.files``.

Package layout:
    passwords.py  hash_password, verify_password (Argon2id)
    tokens.py     access tokens (JWT, HS256) and refresh tokens (stored hashed)
    users.py      ensure_admin, current_user (the Bearer token), CurrentUser
    rights.py     Right, Permissions, Capabilities, FileAccess, the pure rules
                  (permissions_for, capabilities_for) and the dependencies
                  require(right), require_write, require_admin
    schemas.py    UserOut (the User object of docs/API.md), LoginRequest, TokenOut
    router.py     the ``/api/auth`` endpoints: login, refresh, logout, me
"""

from .passwords import hash_password, verify_password
from .rights import (
    Capabilities,
    FileAccess,
    Permissions,
    Right,
    capabilities_for,
    permissions_for,
    require,
    require_admin,
    require_write,
)
from .router import router
from .schemas import UserOut
from .users import CurrentUser, current_user, ensure_admin

__all__ = [
    "hash_password",
    "verify_password",
    "ensure_admin",
    "current_user",
    "CurrentUser",
    "Right",
    "Permissions",
    "Capabilities",
    "FileAccess",
    "permissions_for",
    "capabilities_for",
    "require",
    "require_write",
    "require_admin",
    "UserOut",
    "router",
]
