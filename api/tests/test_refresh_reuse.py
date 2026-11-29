"""Refresh-token reuse detection (docs/API.md "Refresh"; tasks.md section 9)."""

from __future__ import annotations

import logging

import pytest
from helpers import ADMIN_PASSWORD, ADMIN_USERNAME, assert_error, sha256
from test_refresh_logout import (
    actions,
    cookie_from,
    cookie_header,
    login,
    other_user_token,
)


async def rotate(c, token: str) -> str:
    r = await c.post("/api/auth/refresh", headers=cookie_header(token))
    assert r.status_code == 200, r.text
    return cookie_from(r)


def live_count(db) -> int:
    return len(db("SELECT 1 FROM refresh_tokens WHERE revoked_at IS NULL"))


@pytest.mark.asyncio
async def test_reuse_is_401_token_expired_without_new_cookie(make_client):
    async with make_client(login=False) as c:
        a, _ = await login(c)
        await rotate(c, a)
        r = await c.post("/api/auth/refresh", headers=cookie_header(a))
    assert_error(r, 401, "TOKEN_EXPIRED")
    assert "set-cookie" not in r.headers


@pytest.mark.asyncio
async def test_reuse_revokes_the_newer_token_of_the_chain(make_client):
    async with make_client(login=False) as c:
        a, _ = await login(c)
        b = await rotate(c, a)
        await c.post("/api/auth/refresh", headers=cookie_header(a))
        r = await c.post("/api/auth/refresh", headers=cookie_header(b))
    assert_error(r, 401, "TOKEN_EXPIRED")


@pytest.mark.asyncio
async def test_reuse_revokes_the_users_other_sessions_in_the_database(make_client, db):
    async with make_client(login=False) as c:
        a, _ = await login(c)
        other, _ = await login(c)  # a second session
        b = await rotate(c, a)
        assert live_count(db) == 2
        await c.post("/api/auth/refresh", headers=cookie_header(a))
        assert live_count(db) == 0
        assert len(db("SELECT 1 FROM refresh_tokens")) == 3
        r_other = await c.post("/api/auth/refresh", headers=cookie_header(other))
        r_b = await c.post("/api/auth/refresh", headers=cookie_header(b))
    assert_error(r_other, 401, "TOKEN_EXPIRED")
    assert_error(r_b, 401, "TOKEN_EXPIRED")


@pytest.mark.asyncio
async def test_reuse_leaves_another_users_tokens_untouched(make_client, db):
    async with make_client(login=False) as c:
        bob = other_user_token(db)
        a, _ = await login(c)
        await rotate(c, a)
        await c.post("/api/auth/refresh", headers=cookie_header(a))
        [row] = db(
            "SELECT t.revoked_at FROM refresh_tokens t WHERE t.token_hash = :h",
            h=sha256(bob.encode()),
        )
        assert row["revoked_at"] is None
        r = await c.post("/api/auth/refresh", headers=cookie_header(bob))
    assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_revoke_all_is_committed_not_rolled_back_with_the_401(make_client, db):
    async with make_client(login=False) as c:
        a, _ = await login(c)
        b = await rotate(c, a)
        r = await c.post("/api/auth/refresh", headers=cookie_header(a))
        assert r.status_code == 401
    # Read through a separate connection after the request has finished.
    [row] = db("SELECT revoked_at FROM refresh_tokens WHERE token_hash = :h", h=sha256(b.encode()))
    assert row["revoked_at"] is not None


@pytest.mark.asyncio
async def test_token_revoked_by_logout_and_presented_again_is_reuse(make_client, db):
    async with make_client(login=False) as c:
        a, body = await login(c)
        other, _ = await login(c)
        headers = {**cookie_header(a), "Authorization": f"Bearer {body['access_token']}"}
        assert (await c.post("/api/auth/logout", headers=headers)).status_code == 204
        assert live_count(db) == 1  # logout alone touches only this session
        r = await c.post("/api/auth/refresh", headers=cookie_header(a))
        assert_error(r, 401, "TOKEN_EXPIRED")
        assert live_count(db) == 0
        r2 = await c.post("/api/auth/refresh", headers=cookie_header(other))
    assert_error(r2, 401, "TOKEN_EXPIRED")


@pytest.mark.asyncio
async def test_expired_never_revoked_token_is_not_reuse(make_client, db):
    async with make_client(login=False) as c:
        old, _ = await login(c)
        other, _ = await login(c)
        db(
            "UPDATE refresh_tokens SET expires_at = now() - interval '1 second' "
            "WHERE token_hash = :h",
            h=sha256(old.encode()),
        )
        r = await c.post("/api/auth/refresh", headers=cookie_header(old))
        assert_error(r, 401, "TOKEN_EXPIRED")
        assert live_count(db) == 2
        ok = await c.post("/api/auth/refresh", headers=cookie_header(other))
    assert ok.status_code == 200, ok.text


@pytest.mark.asyncio
async def test_unknown_token_revokes_nothing(make_client, db):
    async with make_client(login=False) as c:
        a, _ = await login(c)
        r = await c.post("/api/auth/refresh", headers=cookie_header("never-issued"))
        assert_error(r, 401, "TOKEN_EXPIRED")
        assert live_count(db) == 1
        ok = await c.post("/api/auth/refresh", headers=cookie_header(a))
    assert ok.status_code == 200, ok.text


@pytest.mark.asyncio
async def test_reuse_writes_no_logbook_entry(make_client, db):
    async with make_client(login=False) as c:
        a, _ = await login(c)
        await rotate(c, a)
        await c.post("/api/auth/refresh", headers=cookie_header(a))
    assert actions(db) == ["LOGIN"]


@pytest.mark.asyncio
async def test_reuse_logs_a_warning_without_token_or_hash(make_client, caplog):
    caplog.set_level(logging.DEBUG)
    async with make_client(login=False) as c:
        a, _ = await login(c)
        b = await rotate(c, a)
        caplog.clear()
        await c.post("/api/auth/refresh", headers=cookie_header(a))
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings, "API.md: reuse writes a server-log warning"
    for token in (a, b):
        for needle in (token, sha256(token.encode())):
            assert needle not in caplog.text
            for r in caplog.records:
                assert needle not in str(r.__dict__)


@pytest.mark.asyncio
async def test_logout_does_not_trigger_revoke_all_and_stays_idempotent(make_client, db):
    async with make_client(login=False) as c:
        a, body = await login(c)
        other, _ = await login(c)
        headers = {**cookie_header(a), "Authorization": f"Bearer {body['access_token']}"}
        first = await c.post("/api/auth/logout", headers=headers)
        second = await c.post("/api/auth/logout", headers=headers)
        assert first.status_code == 204 and second.status_code == 204
        assert live_count(db) == 1
        ok = await c.post("/api/auth/refresh", headers=cookie_header(other))
    assert ok.status_code == 200, ok.text
    assert actions(db) == ["LOGIN", "LOGIN", "LOGOUT", "LOGOUT"]


@pytest.mark.asyncio
async def test_user_can_log_in_again_after_reuse(make_client):
    async with make_client(login=False) as c:
        a, _ = await login(c)
        await rotate(c, a)
        await c.post("/api/auth/refresh", headers=cookie_header(a))
        r = await c.post(
            "/api/auth/login", json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD}
        )
        assert r.status_code == 200, r.text
        fresh = cookie_from(r)
        c.cookies.clear()
        ok = await c.post("/api/auth/refresh", headers=cookie_header(fresh))
    assert ok.status_code == 200, ok.text
