"""Authentication and rights: passwords, the first admin, the current user, ``require()``.

There is no login yet: ``current_user`` always returns the admin created at
startup, and ``permissions_for`` allows everything. The names and signatures are
final (docs/API.md "Auth dependencies"); the login pull request changes
``current_user`` to read the access token, the rights rules change
``permissions_for``, and the routes that depend on them don't change.

``app.files`` imports this package, so nothing here may import ``app.files``.

Package layout:
    passwords.py  hash_password (Argon2id)
    users.py      ensure_admin, current_user, CurrentUser
    rights.py     Right, Permissions, Capabilities, FileAccess, the pure rules
                  (permissions_for, capabilities_for) and the dependencies
                  require(right), require_write, require_admin
    schemas.py    UserOut (the User object of docs/API.md)
"""

from .passwords import hash_password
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
from .schemas import UserOut
from .users import CurrentUser, current_user, ensure_admin

__all__ = [
    "hash_password",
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
]
