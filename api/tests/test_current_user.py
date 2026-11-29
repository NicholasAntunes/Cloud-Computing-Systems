"""current_user and GET /api/auth/me (docs/API.md "Current user", error codes; tasks section 9)."""

from __future__ import annotations

import time

import jwt
import pytest
from helpers import ADMIN_PASSWORD, ADMIN_USERNAME, ISO_UTC, assert_error, make_settings, upload

SETTINGS = make_settings()
SECRET = SETTINGS.jwt_secret.get_secret_value()


def token_for(sub, *, secret=SECRET, iat_offset=0, exp_offset=600, algorithm="HS256"):
    now = int(time.time()) + iat_offset
    claims = {"sub": str(sub), "iat": now, "exp": int(time.time()) + exp_offset}
    return jwt.encode(claims, secret, algorithm=algorithm)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def admin_id(db) -> int:
    return db("SELECT id FROM users WHERE username = :u", u=ADMIN_USERNAME)[0]["id"]


def logbook_count(db) -> int:
    return len(db("SELECT id FROM logbook"))


# --- me: success --------------------------------------------------------------


@pytest.mark.asyncio
async def test_me_returns_user_json(client, db):
    r = await client.get("/api/auth/me")
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {
        "id",
        "username",
        "email",
        "role",
        "is_active",
        "created_at",
        "capabilities",
    }
    assert body["id"] == admin_id(db)
    assert body["username"] == ADMIN_USERNAME
    assert body["role"] == "admin"
    assert body["is_active"] is True
    assert ISO_UTC.match(body["created_at"])
    assert body["capabilities"] == {"upload": True, "manage_users": True, "view_logbook": True}


@pytest.mark.asyncio
async def test_me_does_not_write_logbook(client, db):
    await client.get("/api/auth/me")
    assert logbook_count(db) == 0


@pytest.mark.asyncio
async def test_me_reflects_role_change_on_next_request(client, db):
    db("UPDATE users SET role = 'viewer'")
    body = (await client.get("/api/auth/me")).json()
    assert body["role"] == "viewer"
    assert body["capabilities"]["upload"] is False
    assert body["capabilities"]["manage_users"] is False


# --- no token -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_me_without_token_is_not_authenticated(make_client):
    async with make_client(login=False) as c:
        assert_error(await c.get("/api/auth/me"), 401, "NOT_AUTHENTICATED")


@pytest.mark.asyncio
async def test_file_route_without_token_is_not_authenticated(make_client):
    async with make_client(login=False) as c:
        assert_error(await c.get("/api/files"), 401, "NOT_AUTHENTICATED")


@pytest.mark.asyncio
@pytest.mark.parametrize("header", ["Basic YWRtaW46cGFzcw==", "Token abc", "Bearer", ""])
async def test_non_bearer_authorization_is_not_authenticated(make_client, header):
    async with make_client(login=False) as c:
        r = await c.get("/api/auth/me", headers={"Authorization": header})
        assert_error(r, 401, "NOT_AUTHENTICATED")


@pytest.mark.asyncio
async def test_missing_token_writes_no_logbook_entry(make_client, db):
    async with make_client(login=False) as c:
        await c.get("/api/files")
        await c.post("/api/files", files={"file": ("a.txt", b"x", "text/plain")})
    assert logbook_count(db) == 0


# --- invalid tokens -----------------------------------------------------------


@pytest.mark.asyncio
async def test_expired_access_token_is_token_expired(make_client, db):
    async with make_client(login=False) as c:
        t = token_for(admin_id(db), iat_offset=-1000, exp_offset=-10)
        assert_error(await c.get("/api/auth/me", headers=bearer(t)), 401, "TOKEN_EXPIRED")


@pytest.mark.asyncio
async def test_tampered_payload_is_token_expired(make_client, db):
    async with make_client(login=False) as c:
        head, _, sig = token_for(admin_id(db)).split(".")
        forged = token_for(admin_id(db) + 1000).split(".")[1]
        r = await c.get("/api/auth/me", headers=bearer(f"{head}.{forged}.{sig}"))
        assert_error(r, 401, "TOKEN_EXPIRED")


@pytest.mark.asyncio
async def test_tampered_signature_is_token_expired(make_client, db):
    async with make_client(login=False) as c:
        head, payload, sig = token_for(admin_id(db)).split(".")
        flipped = ("A" if sig[0] != "A" else "B") + sig[1:]
        r = await c.get("/api/auth/me", headers=bearer(f"{head}.{payload}.{flipped}"))
        assert_error(r, 401, "TOKEN_EXPIRED")


@pytest.mark.asyncio
async def test_token_signed_with_other_secret_is_token_expired(make_client, db):
    async with make_client(login=False) as c:
        t = token_for(admin_id(db), secret="another-secret-also-longer-than-32-bytes!")
        assert_error(await c.get("/api/auth/me", headers=bearer(t)), 401, "TOKEN_EXPIRED")


@pytest.mark.asyncio
async def test_alg_none_token_is_token_expired(make_client, db):
    async with make_client(login=False) as c:
        now = int(time.time())
        t = jwt.encode(
            {"sub": str(admin_id(db)), "iat": now, "exp": now + 600}, None, algorithm="none"
        )
        assert_error(await c.get("/api/auth/me", headers=bearer(t)), 401, "TOKEN_EXPIRED")


@pytest.mark.asyncio
async def test_garbage_token_is_token_expired(make_client):
    async with make_client(login=False) as c:
        r = await c.get("/api/auth/me", headers=bearer("not-a-jwt"))
        assert_error(r, 401, "TOKEN_EXPIRED")


@pytest.mark.asyncio
@pytest.mark.parametrize("sub", ["999999", "abc", "-1"])
async def test_token_for_unknown_user_is_token_expired(make_client, sub):
    async with make_client(login=False) as c:
        r = await c.get("/api/auth/me", headers=bearer(token_for(sub)))
        assert_error(r, 401, "TOKEN_EXPIRED")


@pytest.mark.asyncio
async def test_invalid_tokens_write_no_logbook_entry(make_client, db):
    async with make_client(login=False) as c:
        expired = token_for(admin_id(db), iat_offset=-1000, exp_offset=-10)
        await c.get("/api/files", headers=bearer(expired))
        await c.get("/api/auth/me", headers=bearer("garbage"))
        await c.post(
            "/api/files",
            files={"file": ("a.txt", b"x", "text/plain")},
            headers=bearer(token_for(999999)),
        )
    assert logbook_count(db) == 0


# --- user reloaded on every request -------------------------------------------


@pytest.mark.asyncio
async def test_deactivated_user_with_valid_token_is_token_expired(client, db):
    assert (await client.get("/api/auth/me")).status_code == 200
    db("UPDATE users SET is_active = false")
    assert_error(await client.get("/api/auth/me"), 401, "TOKEN_EXPIRED")
    assert_error(await client.get("/api/files"), 401, "TOKEN_EXPIRED")


@pytest.mark.asyncio
async def test_deactivated_user_upload_writes_no_logbook_entry(client, db):
    db("UPDATE users SET is_active = false")
    r = await upload(client)
    assert_error(r, 401, "TOKEN_EXPIRED")
    assert logbook_count(db) == 0
    assert db("SELECT id FROM files") == []


@pytest.mark.asyncio
async def test_deleted_user_with_valid_token_is_token_expired(client, db):
    db("TRUNCATE users CASCADE")
    assert_error(await client.get("/api/auth/me"), 401, "TOKEN_EXPIRED")


# --- OpenAPI ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_openapi_has_http_bearer_scheme_on_protected_routes_only(client):
    spec = (await client.get("/api/openapi.json")).json()
    schemes = spec["components"]["securitySchemes"]
    assert any(s.get("type") == "http" and s.get("scheme") == "bearer" for s in schemes.values())
    paths = spec["paths"]
    assert paths["/api/auth/me"]["get"].get("security")
    assert paths["/api/files"]["get"].get("security")
    assert not paths["/api/auth/login"]["post"].get("security")
    health = [p for p in paths if p.startswith("/api/health")]
    assert health
    for p in health:
        assert not paths[p]["get"].get("security")


# --- end to end ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_login_then_me_then_upload_round_trip(make_client, db):
    async with make_client(login=False) as c:
        r = await c.post(
            "/api/auth/login", json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD}
        )
        assert r.status_code == 200, r.text
        headers = bearer(r.json()["access_token"])
        c.cookies.clear()

        me = await c.get("/api/auth/me", headers=headers)
        assert me.status_code == 200, me.text
        assert me.json()["id"] == r.json()["user"]["id"]

        up = await c.post(
            "/api/files", files={"file": ("a.txt", b"hello", "text/plain")}, headers=headers
        )
        assert up.status_code == 201, up.text
    actions = [e["action"] for e in db("SELECT action FROM logbook ORDER BY id")]
    assert actions[0] == "LOGIN"
    assert len(actions) == 2
    uploaded = db("SELECT user_id FROM logbook ORDER BY id")[1]["user_id"]
    assert uploaded == r.json()["user"]["id"]
