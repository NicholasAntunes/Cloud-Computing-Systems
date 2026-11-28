"""LogBook entries written by the file routes (docs/API.md "LogEntry", "Who writes what")."""

from __future__ import annotations

import pytest
from helpers import ADMIN_USERNAME, random_uuid, upload


def entries(db) -> list:
    return db("SELECT * FROM logbook ORDER BY id")


def admin_id(db) -> int:
    return db("SELECT id FROM users WHERE username = :u", u=ADMIN_USERNAME)[0]["id"]


@pytest.mark.asyncio
async def test_upload_writes_one_success_entry(client, db):
    r = await upload(client, "a.txt", b"hello", "text/plain")
    assert r.status_code == 201, r.text
    [e] = entries(db)
    assert e["action"] == "UPLOAD"
    assert e["success"] is True
    assert e["user_id"] == admin_id(db)
    assert e["username"] == ADMIN_USERNAME
    assert str(e["file_id"]) == r.json()["id"]
    assert e["version_no"] == 1
    assert e["details"] is None


@pytest.mark.asyncio
async def test_list_writes_one_success_entry(client, db):
    r = await client.get("/api/files")
    assert r.status_code == 200, r.text
    [e] = entries(db)
    assert e["action"] == "LIST"
    assert e["success"] is True
    assert e["user_id"] == admin_id(db)
    assert e["username"] == ADMIN_USERNAME
    assert e["file_id"] is None
    assert e["version_no"] is None


@pytest.mark.asyncio
async def test_download_writes_one_success_entry(client, db):
    file_id = (await upload(client, data=b"abc")).json()["id"]
    db("DELETE FROM logbook")
    r = await client.get(f"/api/files/{file_id}/download")
    assert r.status_code == 200, r.text
    assert r.content == b"abc"
    [e] = entries(db)
    assert e["action"] == "DOWNLOAD"
    assert e["success"] is True
    assert e["user_id"] == admin_id(db)
    assert str(e["file_id"]) == file_id
    assert e["version_no"] == 1


@pytest.mark.asyncio
async def test_download_of_guessed_id_writes_failed_entry(client, db):
    guessed = random_uuid()
    r = await client.get(f"/api/files/{guessed}/download")
    assert r.status_code == 404
    [e] = entries(db)
    assert e["action"] == "DOWNLOAD"
    assert e["success"] is False
    assert e["user_id"] == admin_id(db)
    assert str(e["file_id"]) == guessed
    assert e["version_no"] is None
    assert e["details"] == {"error": "NOT_FOUND"}


@pytest.mark.asyncio
async def test_too_large_upload_writes_one_failed_entry(make_client, db):
    async with make_client(max_upload_mb=1) as client:
        r = await upload(client, data=b"x" * (1024 * 1024 + 1))
    assert r.status_code == 413, r.text
    [e] = entries(db)
    assert e["action"] == "UPLOAD"
    assert e["success"] is False
    assert e["user_id"] == admin_id(db)
    assert e["details"] == {"error": "FILE_TOO_LARGE"}


@pytest.mark.asyncio
async def test_upload_with_failing_database_step_leaves_only_failed_entry(
    make_client, db, monkeypatch
):
    from sqlalchemy.exc import OperationalError

    from app.files import service

    async def broken(*args, **kwargs):
        raise OperationalError("SELECT 1", {}, Exception("db down"))

    monkeypatch.setattr(service, "get_file", broken)
    async with make_client() as client:
        r = await upload(client)
    assert r.status_code >= 500, r.text
    assert db("SELECT count(*) AS n FROM files")[0]["n"] == 0
    [e] = entries(db)
    assert e["action"] == "UPLOAD"
    assert e["success"] is False
    assert e["details"] is not None and "error" in e["details"]


@pytest.mark.asyncio
async def test_detail_route_writes_nothing(client, db):
    file_id = (await upload(client)).json()["id"]
    db("DELETE FROM logbook")
    assert (await client.get(f"/api/files/{file_id}")).status_code == 200
    assert (await client.get(f"/api/files/{random_uuid()}")).status_code == 404
    assert entries(db) == []


@pytest.mark.asyncio
async def test_unlogged_routes_write_nothing(client, db):
    assert (await client.get("/api/health")).status_code == 200
    assert (await client.get("/api/no-such-route")).status_code == 404
    assert (await client.delete("/api/files")).status_code == 405
    assert entries(db) == []


@pytest.mark.asyncio
async def test_check_scenario_gives_four_rows_last_one_failed(client, db):
    file_id = (await upload(client, data=b"abc")).json()["id"]
    assert (await client.get("/api/files")).status_code == 200
    assert (await client.get(f"/api/files/{file_id}/download")).status_code == 200
    assert (await client.get(f"/api/files/{random_uuid()}/download")).status_code == 404
    rows = entries(db)
    assert [(r["action"], r["success"]) for r in rows] == [
        ("UPLOAD", True),
        ("LIST", True),
        ("DOWNLOAD", True),
        ("DOWNLOAD", False),
    ]
    assert rows[-1]["details"] == {"error": "NOT_FOUND"}
