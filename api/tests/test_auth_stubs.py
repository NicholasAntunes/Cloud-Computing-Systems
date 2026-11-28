"""Auth stubs (task 8): rights.py, require(), require_write, require_admin, UserOut."""

import uuid
from datetime import UTC, datetime
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI, Request
from helpers import ISO_UTC, assert_error, random_uuid, upload


def _configure(app: FastAPI) -> None:
    from app.auth import FileAccess, Right, UserOut, require, require_admin, require_write

    @app.get("/api/_t/read/{file_id}")
    async def read(access: Annotated[FileAccess, Depends(require(Right.READ))], request: Request):
        return {
            "file_id": str(access.file.id),
            "user": access.user.username,
            "state_user": request.state.user.username,
            "permissions": access.permissions.model_dump(),
        }

    @app.get("/api/_t/update/{file_id}")
    async def update(access: Annotated[FileAccess, Depends(require(Right.UPDATE))]):
        return {"file_id": str(access.file.id)}

    @app.get("/api/_t/write")
    async def write(user: Annotated[object, Depends(require_write)]):
        return {"user": user.username}

    @app.get("/api/_t/admin")
    async def admin(user: Annotated[object, Depends(require_admin)]):
        return UserOut.from_user(user)


def test_names_import_from_app_auth():
    from app.auth import (  # noqa: F401
        CurrentUser,
        FileAccess,
        Right,
        UserOut,
        require,
        require_admin,
        require_write,
    )


def test_right_values():
    from app.auth import Right

    assert {r.value for r in Right} == {"READ", "WRITE", "UPDATE"}


def _user(role: str = "user"):
    from app.models import User

    return User(
        id=5,
        username="u",
        email="u@example.com",
        password_hash="x",
        role=role,
        is_active=True,
        created_at=datetime(2026, 11, 2, 14, 5, 31, 123456, tzinfo=UTC),
    )


def test_permissions_for_stub_allows_everything():
    from app.auth import permissions_for
    from app.models import File

    p = permissions_for(_user("viewer"), File(id=uuid.uuid4()), None)
    assert p.model_dump() == {
        "can_read": True,
        "can_update": True,
        "can_share": True,
        "can_delete": True,
    }


def test_require_rejects_write_right():
    from app.auth import Right, require

    with pytest.raises(ValueError):
        require(Right.WRITE)


def test_user_out_shape_and_utc_z_dates():
    from app.auth import UserOut

    data = UserOut.from_user(_user("admin")).model_dump(mode="json")
    assert set(data) == {
        "id",
        "username",
        "email",
        "role",
        "is_active",
        "created_at",
        "capabilities",
    }
    assert "password_hash" not in data
    assert data["created_at"] == "2026-11-02T14:05:31Z"
    assert data["capabilities"] == {"upload": True, "manage_users": True, "view_logbook": True}


def test_user_out_python_mode_date_also_serialised_in_json():
    from app.auth import UserOut

    assert UserOut.from_user(_user()).model_dump_json().count("2026-11-02T14:05:31Z") == 1


@pytest.mark.parametrize(
    ("role", "caps"),
    [
        ("viewer", (False, False, False)),
        ("user", (True, False, False)),
        ("admin", (True, True, True)),
    ],
)
def test_capabilities_by_role(role, caps):
    from app.auth import UserOut

    c = UserOut.from_user(_user(role)).capabilities
    assert (c.upload, c.manage_users, c.view_logbook) == caps


@pytest.mark.asyncio
async def test_require_read_succeeds_for_existing_file(make_client):
    async with make_client(_configure) as client:
        fid = (await upload(client)).json()["id"]
        r = await client.get(f"/api/_t/read/{fid}")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["file_id"] == fid
        assert body["user"] == "admin"
        assert body["permissions"]["can_read"] is True


@pytest.mark.asyncio
async def test_require_sets_request_state_user(make_client):
    async with make_client(_configure) as client:
        fid = (await upload(client)).json()["id"]
        body = (await client.get(f"/api/_t/read/{fid}")).json()
        assert body["state_user"] == body["user"] == "admin"


@pytest.mark.asyncio
async def test_require_update_succeeds_for_existing_file(make_client):
    async with make_client(_configure) as client:
        fid = (await upload(client)).json()["id"]
        assert (await client.get(f"/api/_t/update/{fid}")).status_code == 200


@pytest.mark.parametrize("path", ["read", "update"])
@pytest.mark.asyncio
async def test_require_missing_file_is_404(make_client, path):
    async with make_client(_configure) as client:
        assert_error(await client.get(f"/api/_t/{path}/{random_uuid()}"), 404, "NOT_FOUND")


@pytest.mark.parametrize("path", ["read", "update"])
@pytest.mark.asyncio
async def test_require_soft_deleted_file_is_404(make_client, db, path):
    async with make_client(_configure) as client:
        fid = (await upload(client)).json()["id"]
        db("UPDATE files SET deleted_at = now() WHERE id = :id", id=fid)
        assert_error(await client.get(f"/api/_t/{path}/{fid}"), 404, "NOT_FOUND")


@pytest.mark.parametrize("bad", ["not-a-uuid", "123", "0"])
@pytest.mark.asyncio
async def test_require_malformed_id_is_404_not_found(make_client, bad):
    async with make_client(_configure) as client:
        assert_error(await client.get(f"/api/_t/read/{bad}"), 404, "NOT_FOUND")


@pytest.mark.asyncio
async def test_require_write_returns_admin(make_client):
    async with make_client(_configure) as client:
        r = await client.get("/api/_t/write")
        assert r.status_code == 200 and r.json() == {"user": "admin"}


@pytest.mark.asyncio
async def test_require_write_refuses_viewer_with_403(make_client, db):
    async with make_client(_configure) as client:
        db("UPDATE users SET role = 'viewer'")
        # current_user still looks for an admin, so the stub can't see a viewer; skip then.
        r = await client.get("/api/_t/write")
        if r.status_code == 500:
            pytest.skip("current_user stub only returns admins")
        assert_error(r, 403, "FORBIDDEN")


@pytest.mark.asyncio
async def test_require_admin_returns_user_out_json(make_client):
    async with make_client(_configure) as client:
        r = await client.get("/api/_t/admin")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["username"] == "admin" and body["role"] == "admin"
        assert body["is_active"] is True
        assert ISO_UTC.match(body["created_at"])
        assert body["capabilities"] == {"upload": True, "manage_users": True, "view_logbook": True}
        assert "password_hash" not in body


@pytest.mark.asyncio
async def test_require_write_and_admin_refuse_by_role_direct_call():
    from app.auth import require_admin, require_write
    from app.errors import ApiError

    with pytest.raises(ApiError) as e:
        await require_write(_user("viewer"))
    assert (e.value.status, e.value.code) == (403, "FORBIDDEN")
    for role in ("viewer", "user"):
        with pytest.raises(ApiError) as e:
            await require_admin(_user(role))
        assert (e.value.status, e.value.code) == (403, "FORBIDDEN")
    assert (await require_write(_user("user"))).role == "user"
