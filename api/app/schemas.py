"""Pieces shared by the response bodies of several packages (docs/API.md "General rules").

Kept outside ``app.files`` and ``app.auth`` so that both (and ``app.logbook``) can
use them: ``app.files`` imports ``app.auth``, so ``app.auth`` must never import
``app.files``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from pydantic import PlainSerializer, WithJsonSchema


def _utc_iso(value: datetime) -> str:
    """``2026-11-02T14:05:31Z``: UTC, whole seconds, ``Z`` (docs/API.md "Dates")."""
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


UtcDateTime = Annotated[
    datetime,
    PlainSerializer(_utc_iso, return_type=str),
    WithJsonSchema({"type": "string", "format": "date-time"}),
]
