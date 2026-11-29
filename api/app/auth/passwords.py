"""Password hashing and checking with Argon2id (argon2-cffi).

argon2-cffi's defaults are Argon2id with the RFC 9106 low-memory profile (64 MiB,
3 passes, 4 lanes) and a random 16-byte salt. The hash is a PHC string
(``$argon2id$v=19$m=65536,t=3,p=4$<salt>$<hash>``) that carries its own salt and
parameters, so the parameters can be raised later without breaking old hashes.
"""

from __future__ import annotations

import asyncio
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

_hasher = PasswordHasher()

# Checked instead of a real hash when the username doesn't exist, so an unknown
# username costs the same Argon2 work as a wrong password and the response time
# doesn't reveal which usernames exist. Made once, by the same hasher, so it has
# the same parameters as the real hashes; its random password is thrown away.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(32))


async def hash_password(password: str) -> str:
    """Hash ``password`` for ``users.password_hash``.

    Argon2 is slow on purpose (about 50–100 ms of CPU and 64 MiB of memory), so
    it runs in a worker thread instead of blocking every other request.
    """
    return await asyncio.to_thread(_hasher.hash, password)


async def verify_password(password: str, password_hash: str | None) -> bool:
    """Whether ``password`` matches ``password_hash`` (``users.password_hash``).

    Pass ``None`` when the username doesn't exist: ``password`` is then checked
    against a dummy hash, which takes as long as a real check, and the answer is
    ``False``. Runs in a worker thread, like ``hash_password``.

    Never raises for a wrong password or a malformed hash: both are ``False``.
    """
    if password_hash is None:
        await asyncio.to_thread(_verify, password, _DUMMY_HASH)
        return False
    return await asyncio.to_thread(_verify, password, password_hash)


def _verify(password: str, password_hash: str) -> bool:
    """argon2-cffi's check, with its "no match" and "not a hash" errors as ``False``.

    The password is encoded to UTF-8 as argon2-cffi would, except that an unpaired
    surrogate (JSON can carry ``"\\ud800"``, UTF-8 can't) is kept as its raw bytes
    instead of raising. Strict UTF-8 never produces those bytes, so no stored hash
    can match them: the answer is ``False``, after the same Argon2 work.
    """
    try:
        return _hasher.verify(password_hash, password.encode("utf-8", "surrogatepass"))
    except (VerificationError, InvalidHashError):
        return False
