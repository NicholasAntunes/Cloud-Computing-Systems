"""Refresh and logout (docs/API.md "Refresh", "Logout"; tasks.md section 9)."""

from __future__ import annotations

import asyncio
import hashlib

import jwt
import pytest
from helpers import ADMIN_PASSWORD, ADMIN_USERNAME, assert_error

SECRET = "test-jwt-secret-that-is-at-least-32-bytes-long"


def cookie_header(token: str) -> dict[str, str]:
    # httpx won't send a Secure cookie to http://test: send it by hand.
    return {"Cookie": f"refresh_token={token}"}


def cookie_from(response) -> str:
    [c] = [c for c in response.headers.get_list("set-cookie") if c.startswith("refresh_token=")]
    return c.split(";")[0].split("=", 1)[1]


def raw_cookie(response) -> str:
    [c] = [c for c in response.headers.get_list("set-cookie") if c.startswith("refresh_token=")]
    return c


async def login(client) -> tuple[str, dict]:
    r = await client.post(
        "/api/auth/login", json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD}
    )
    assert r.status_code == 200, r.text
    client.cookies.clear()
    return cookie_from(r), r.json()


def actions(db) -> list[str]:
    return [e["action"] for e in db("SELECT action FROM logbook ORDER BY id")]


def other_user_token(db, token: str = "bobs-refresh-token") -> str:
    db(
        "INSERT INTO users (username, email, password_hash, role, is_active) "
        "VALUES ('bob', 'bob@example.com', 'x', 'user', true)"
    )
    [bob] = db("SELECT id FROM users WHERE username = 'bob'")
    db(
        "INSERT INTO refresh_tokens (user_id, token_hash, expires_at) "
        "VALUES (:u, :h, now() + interval '1 day')",
        u=bob["id"],
        h=hashlib.sha256(token.encode()).hexdigest(),
    )
    return token


# --- refresh -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_refresh_returns_login_shaped_body_and_new_cookie(make_client):
    async with make_client(jwt_secret=SECRET, login=False) as c:
        old, first = await login(c)
        r = await c.post("/api/auth/refresh", headers=cookie_header(old))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 900
    assert body["user"] == first["user"]
    claims = jwt.decode(body["access_token"], SECRET, algorithms=["HS256"])
    assert claims["sub"] == str(first["user"]["id"])
    assert cookie_from(r) != old


@pytest.mark.asyncio
async def test_refresh_cookie_has_required_attributes(make_client):
    async with make_client(login=False) as c:
        old, _ = await login(c)
        r = await c.post("/api/auth/refresh", headers=cookie_header(old))
    attrs = [a.strip().lower() for a in raw_cookie(r).split(";")[1:]]
    for a in ("httponly", "secure", "samesite=strict", "path=/api/auth", "max-age=604800"):
        assert a in attrs


@pytest.mark.asyncio
async def test_refresh_rotates_and_old_token_is_refused(make_client, db):
    async with make_client(login=False) as c:
        old, _ = await login(c)
        r = await c.post("/api/auth/refresh", headers=cookie_header(old))
        assert r.status_code == 200
        again = await c.post("/api/auth/refresh", headers=cookie_header(old))
    assert_error(again, 401, "TOKEN_EXPIRED")
    rows = db("SELECT token_hash, revoked_at FROM refresh_tokens ORDER BY id")
    assert len(rows) == 2
    assert rows[0]["revoked_at"] is not None
    assert rows[0]["token_hash"] == hashlib.sha256(old.encode()).hexdigest()
    # Reuse detection: presenting the old token again revoked the new one too.
    assert rows[1]["revoked_at"] is not None
    assert rows[1]["token_hash"] == hashlib.sha256(cookie_from(r).encode()).hexdigest()


@pytest.mark.asyncio
async def test_new_refresh_token_can_be_used_again(make_client):
    async with make_client(login=False) as c:
        old, _ = await login(c)
        r1 = await c.post("/api/auth/refresh", headers=cookie_header(old))
        r2 = await c.post("/api/auth/refresh", headers=cookie_header(cookie_from(r1)))
    assert r2.status_code == 200, r2.text


@pytest.mark.asyncio
async def test_access_token_from_refresh_works_on_me(make_client):
    async with make_client(login=False) as c:
        old, _ = await login(c)
        r = await c.post("/api/auth/refresh", headers=cookie_header(old))
        me = await c.get(
            "/api/auth/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"}
        )
    assert me.status_code == 200, me.text
    assert me.json()["username"] == ADMIN_USERNAME


@pytest.mark.asyncio
async def test_refresh_needs_no_access_token_and_writes_no_logbook_entry(make_client, db):
    async with make_client(login=False) as c:
        old, _ = await login(c)
        await c.post("/api/auth/refresh", headers=cookie_header(old))
        await c.post("/api/auth/refresh", headers=cookie_header(old))  # refused too
    assert actions(db) == ["LOGIN"]


@pytest.mark.asyncio
async def test_refresh_without_cookie_is_not_authenticated(make_client, db):
    async with make_client(login=False) as c:
        r = await c.post("/api/auth/refresh")
    assert_error(r, 401, "NOT_AUTHENTICATED")
    assert db("SELECT * FROM refresh_tokens") == []


@pytest.mark.asyncio
async def test_refresh_with_empty_cookie_is_refused(make_client):
    async with make_client(login=False) as c:
        r = await c.post("/api/auth/refresh", headers=cookie_header(""))
    assert r.status_code == 401
    assert r.json()["error"]["code"] in {"NOT_AUTHENTICATED", "TOKEN_EXPIRED"}


@pytest.mark.asyncio
@pytest.mark.parametrize("token", ["not-a-real-token", "Ünïcödé", "a" * 5000])
async def test_refresh_with_unknown_token_is_token_expired(make_client, db, token):
    async with make_client(login=False) as c:
        r = await c.post("/api/auth/refresh", headers={"Cookie": f"refresh_token={token}".encode()})
    assert r.status_code == 401, r.text
    assert r.json()["error"]["code"] == "TOKEN_EXPIRED"
    assert "set-cookie" not in r.headers
    assert db("SELECT * FROM refresh_tokens") == []


@pytest.mark.asyncio
async def test_refresh_with_expired_token_is_token_expired_and_changes_nothing(make_client, db):
    async with make_client(login=False) as c:
        old, _ = await login(c)
        db("UPDATE refresh_tokens SET expires_at = now() - interval '1 second'")
        r = await c.post("/api/auth/refresh", headers=cookie_header(old))
    assert_error(r, 401, "TOKEN_EXPIRED")
    assert "set-cookie" not in r.headers
    [row] = db("SELECT revoked_at FROM refresh_tokens")
    assert row["revoked_at"] is None


@pytest.mark.asyncio
async def test_refresh_with_deactivated_user_is_token_expired(make_client, db):
    async with make_client(login=False) as c:
        old, _ = await login(c)
        db("UPDATE users SET is_active = false WHERE username = :u", u=ADMIN_USERNAME)
        r = await c.post("/api/auth/refresh", headers=cookie_header(old))
    assert_error(r, 401, "TOKEN_EXPIRED")
    assert "set-cookie" not in r.headers
    assert len(db("SELECT * FROM refresh_tokens")) == 1


@pytest.mark.asyncio
async def test_concurrent_refreshes_with_same_cookie_give_exactly_one_200(make_client, db):
    async with make_client(login=False) as c:
        old, _ = await login(c)
        results = await asyncio.gather(
            *(c.post("/api/auth/refresh", headers=cookie_header(old)) for _ in range(5))
        )
    codes = sorted(r.status_code for r in results)
    assert codes == [200, 401, 401, 401, 401]
    for r in results:
        if r.status_code == 401:
            assert r.json()["error"]["code"] == "TOKEN_EXPIRED"
    # Reuse detection: each refused refresh presented a revoked token, which
    # revoked the winner's new token too (the trade-off in docs/API.md "Refresh").
    live = db("SELECT * FROM refresh_tokens WHERE revoked_at IS NULL")
    assert len(live) == 0


# --- logout --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_logout_is_204_revokes_token_clears_cookie_and_logs(make_client, db):
    async with make_client(login=False) as c:
        old, body = await login(c)
        headers = {**cookie_header(old), "Authorization": f"Bearer {body['access_token']}"}
        r = await c.post("/api/auth/logout", headers=headers)
    assert r.status_code == 204, r.text
    assert r.content == b""
    cookie = raw_cookie(r)
    assert cookie.startswith("refresh_token=")
    attrs = [a.strip().lower() for a in cookie.split(";")[1:]]
    assert "max-age=0" in attrs
    assert "path=/api/auth" in attrs
    [row] = db("SELECT revoked_at FROM refresh_tokens")
    assert row["revoked_at"] is not None
    [_, e] = db("SELECT * FROM logbook ORDER BY id")
    assert e["action"] == "LOGOUT"
    assert e["success"] is True
    assert e["user_id"] == body["user"]["id"]
    assert e["username"] == ADMIN_USERNAME
    assert e["file_id"] is None


@pytest.mark.asyncio
async def test_refresh_after_logout_is_token_expired(make_client):
    async with make_client(login=False) as c:
        old, body = await login(c)
        headers = {**cookie_header(old), "Authorization": f"Bearer {body['access_token']}"}
        assert (await c.post("/api/auth/logout", headers=headers)).status_code == 204
        r = await c.post("/api/auth/refresh", headers=cookie_header(old))
    assert_error(r, 401, "TOKEN_EXPIRED")


@pytest.mark.asyncio
async def test_logout_without_cookie_is_still_204_with_logout_entry(client, db):
    r = await client.post("/api/auth/logout")
    assert r.status_code == 204, r.text
    [e] = db("SELECT * FROM logbook")
    assert e["action"] == "LOGOUT"
    assert e["success"] is True


@pytest.mark.asyncio
async def test_logout_with_already_revoked_cookie_is_204_with_entry(make_client, db):
    async with make_client(login=False) as c:
        old, body = await login(c)
        headers = {**cookie_header(old), "Authorization": f"Bearer {body['access_token']}"}
        await c.post("/api/auth/logout", headers=headers)
        r = await c.post("/api/auth/logout", headers=headers)
    assert r.status_code == 204
    assert actions(db) == ["LOGIN", "LOGOUT", "LOGOUT"]


@pytest.mark.asyncio
async def test_logout_with_unknown_cookie_is_204(client, db):
    r = await client.post("/api/auth/logout", headers=cookie_header("nonsense"))
    assert r.status_code == 204
    assert actions(db) == ["LOGOUT"]


@pytest.mark.asyncio
async def test_logout_without_access_token_is_not_authenticated_and_revokes_nothing(
    make_client, db
):
    async with make_client(login=False) as c:
        old, _ = await login(c)
        r = await c.post("/api/auth/logout", headers=cookie_header(old))
    assert_error(r, 401, "NOT_AUTHENTICATED")
    [row] = db("SELECT revoked_at FROM refresh_tokens")
    assert row["revoked_at"] is None
    assert actions(db) == ["LOGIN"]


@pytest.mark.asyncio
async def test_logout_with_expired_access_token_is_token_expired_and_revokes_nothing(
    make_client, db
):
    import time

    async with make_client(jwt_secret=SECRET, login=False) as c:
        old, body = await login(c)
        now = int(time.time())
        expired = jwt.encode(
            {"sub": str(body["user"]["id"]), "iat": now - 1000, "exp": now - 10},
            SECRET,
            algorithm="HS256",
        )
        r = await c.post(
            "/api/auth/logout",
            headers={**cookie_header(old), "Authorization": f"Bearer {expired}"},
        )
    assert_error(r, 401, "TOKEN_EXPIRED")
    [row] = db("SELECT revoked_at FROM refresh_tokens")
    assert row["revoked_at"] is None


@pytest.mark.asyncio
async def test_logout_leaves_other_sessions_of_same_user_valid(make_client):
    async with make_client(login=False) as c:
        phone, body = await login(c)
        laptop, _ = await login(c)
        headers = {**cookie_header(phone), "Authorization": f"Bearer {body['access_token']}"}
        assert (await c.post("/api/auth/logout", headers=headers)).status_code == 204
        r = await c.post("/api/auth/refresh", headers=cookie_header(laptop))
    assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_logout_does_not_revoke_another_users_token(make_client, db):
    async with make_client() as c:  # admin's access token, bob's cookie
        bob = other_user_token(db)
        r = await c.post("/api/auth/logout", headers=cookie_header(bob))
        assert r.status_code == 204
        [row] = db("SELECT revoked_at FROM refresh_tokens")
        assert row["revoked_at"] is None
        again = await c.post("/api/auth/refresh", headers=cookie_header(bob))
    assert again.status_code == 200, again.text


# --- the section's Check -------------------------------------------------------


@pytest.mark.asyncio
async def test_check_sequence_login_me_upload_logout_refresh_401(make_client, db):
    async with make_client(login=False) as c:
        old, body = await login(c)
        bearer = {"Authorization": f"Bearer {body['access_token']}"}
        assert (await c.get("/api/auth/me", headers=bearer)).status_code == 200
        up = await c.post(
            "/api/files", files={"file": ("a.txt", b"hello", "text/plain")}, headers=bearer
        )
        assert up.status_code == 201, up.text
        out = await c.post("/api/auth/logout", headers={**bearer, **cookie_header(old)})
        assert out.status_code == 204
        r = await c.post("/api/auth/refresh", headers=cookie_header(old))
    assert_error(r, 401, "TOKEN_EXPIRED")
    rows = db("SELECT action, success FROM logbook ORDER BY id")
    assert [e["action"] for e in rows] == ["LOGIN", "UPLOAD", "LOGOUT"]
    assert all(e["success"] for e in rows)
