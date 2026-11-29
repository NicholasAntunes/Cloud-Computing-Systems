"""POST /api/files needs the WRITE right (docs/API.md "Upload", "Auth dependencies")."""

from __future__ import annotations

import pytest
from helpers import assert_error, auth_headers, make_settings, upload

from app import storage

SETTINGS = make_settings()
# Over max_upload_mb=1 plus the multipart slack (1 MiB), so the Content-Length check
# itself refuses it, not upload_stream's limit (see test_files.py).
BIG = 3 * 1024 * 1024


def add_user(db, username: str, role: str) -> int:
    return db(
        "INSERT INTO users (username, email, password_hash, role, is_active) "
        "VALUES (:u, :e, 'x', :r, true) RETURNING id",
        u=username,
        e=f"{username}@example.com",
        r=role,
    )[0]["id"]


def nothing_stored(db) -> None:
    assert db("SELECT id FROM files") == []
    assert db("SELECT id FROM file_versions") == []


@pytest.mark.asyncio
async def test_viewer_upload_is_403_and_stores_nothing(client, db):
    vid = add_user(db, "vera", "viewer")
    r = await client.post(
        "/api/files",
        files={"file": ("a.txt", b"hello", "text/plain")},
        headers=auth_headers(vid, SETTINGS),
    )
    assert_error(r, 403, "FORBIDDEN")
    nothing_stored(db)
    assert await storage.list_blobs() == []


@pytest.mark.asyncio
async def test_viewer_upload_writes_one_failed_upload_entry(client, db):
    vid = add_user(db, "vera", "viewer")
    r = await client.post(
        "/api/files",
        files={"file": ("a.txt", b"hello", "text/plain")},
        headers=auth_headers(vid, SETTINGS),
    )
    assert_error(r, 403, "FORBIDDEN")
    [e] = db("SELECT * FROM logbook")
    assert e["action"] == "UPLOAD"
    assert e["success"] is False
    assert e["user_id"] == vid
    assert e["username"] == "vera"
    assert e["file_id"] is None
    assert e["details"] == {"error": "FORBIDDEN"}


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["user", "admin"])
async def test_writer_roles_can_upload(client, db, role):
    uid = add_user(db, f"w_{role}", role)
    r = await client.post(
        "/api/files",
        files={"file": ("a.txt", b"hello", "text/plain")},
        headers=auth_headers(uid, SETTINGS),
    )
    assert r.status_code == 201, r.text
    assert r.json()["current_version"] == 1


@pytest.mark.asyncio
async def test_upload_without_token_is_401_and_writes_nothing(make_client, db):
    async with make_client(login=False) as client:
        r = await upload(client, data=b"hello")
        assert_error(r, 401, "NOT_AUTHENTICATED")
        assert await storage.list_blobs() == []
    nothing_stored(db)
    assert db("SELECT id FROM logbook") == []


@pytest.mark.asyncio
async def test_viewer_with_too_large_content_length_gets_403_not_413(make_client, db):
    async with make_client(max_upload_mb=1) as client:
        vid = add_user(db, "vera", "viewer")
        r = await client.post(
            "/api/files",
            files={"file": ("big.bin", b"x" * BIG, "application/octet-stream")},
            headers=auth_headers(vid, SETTINGS),
        )
        assert_error(r, 403, "FORBIDDEN")
        assert await storage.list_blobs() == []
    nothing_stored(db)
    [e] = db("SELECT * FROM logbook")
    assert e["action"] == "UPLOAD" and e["success"] is False
    assert e["details"] == {"error": "FORBIDDEN"}


@pytest.mark.asyncio
async def test_writer_with_too_large_content_length_still_gets_413(make_client, db):
    async with make_client(max_upload_mb=1) as client:
        uid = add_user(db, "wendy", "user")
        r = await client.post(
            "/api/files",
            files={"file": ("big.bin", b"x" * BIG, "application/octet-stream")},
            headers=auth_headers(uid, SETTINGS),
        )
        assert_error(r, 413, "FILE_TOO_LARGE")
        assert await storage.list_blobs() == []
    nothing_stored(db)


@pytest.mark.asyncio
async def test_user_demoted_to_viewer_is_refused_with_the_same_token(client, db):
    uid = add_user(db, "wendy", "user")
    headers = auth_headers(uid, SETTINGS)
    files = {"file": ("a.txt", b"hello", "text/plain")}
    assert (await client.post("/api/files", files=files, headers=headers)).status_code == 201
    db("UPDATE users SET role = 'viewer' WHERE id = :i", i=uid)
    r = await client.post("/api/files", files=files, headers=headers)
    assert_error(r, 403, "FORBIDDEN")
    assert len(db("SELECT id FROM files")) == 1
