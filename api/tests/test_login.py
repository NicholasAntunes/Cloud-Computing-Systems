"""Login and tokens (docs/API.md "Login", "Tokens", "LogEntry"; tasks.md section 9)."""

from __future__ import annotations

import hashlib
import json
import time
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from helpers import ADMIN_PASSWORD, ADMIN_USERNAME, assert_error, make_settings

SECRET = "test-jwt-secret-that-is-at-least-32-bytes-long"


def creds(username=ADMIN_USERNAME, password=ADMIN_PASSWORD):
    return {"username": username, "password": password}


def logbook(db) -> list:
    return db("SELECT * FROM logbook ORDER BY id")


JSON_HEADERS = {"Content-Type": "application/json"}


def post_login(client, body: dict):
    """POST ``body`` as ASCII JSON: an unpaired surrogate becomes a ``\\ud800`` escape.

    httpx's ``json=`` sends UTF-8, which can't carry an unpaired surrogate, but a
    client can send the escape, and Python's JSON parser turns it back into one.
    """
    return client.post("/api/auth/login", content=json.dumps(body), headers=JSON_HEADERS)


# --- login over HTTP -----------------------------------------------------------


@pytest.mark.asyncio
async def test_login_succeeds_with_token_and_user(make_client):
    async with make_client(jwt_secret=SECRET) as client:
        r = await client.post("/api/auth/login", json=creds())
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["token_type"] == "bearer"
        assert body["expires_in"] == 900
        assert body["user"]["username"] == ADMIN_USERNAME
        assert body["user"]["role"] == "admin"
        assert "password_hash" not in body["user"]
        claims = jwt.decode(body["access_token"], SECRET, algorithms=["HS256"])
        assert claims["sub"] == str(body["user"]["id"])
        assert {"sub", "iat", "exp"} <= set(claims)
        assert claims["exp"] - claims["iat"] == 900


@pytest.mark.asyncio
async def test_login_sets_refresh_cookie_with_required_attributes(make_client):
    async with make_client(jwt_secret=SECRET) as client:
        r = await client.post("/api/auth/login", json=creds())
    cookies = r.headers.get_list("set-cookie")
    [cookie] = [c for c in cookies if c.startswith("refresh_token=")]
    attrs = [a.strip().lower() for a in cookie.split(";")[1:]]
    assert "httponly" in attrs
    assert "secure" in attrs
    assert "samesite=strict" in attrs
    assert "path=/api/auth" in attrs
    assert "max-age=604800" in attrs


@pytest.mark.asyncio
async def test_refresh_token_stored_only_as_sha256_hash(make_client, db):
    async with make_client(jwt_secret=SECRET) as client:
        r = await client.post("/api/auth/login", json=creds())
    cookie = [c for c in r.headers.get_list("set-cookie") if c.startswith("refresh_token=")][0]
    token = cookie.split(";")[0].split("=", 1)[1]
    assert len(token) >= 43
    [row] = db("SELECT * FROM refresh_tokens")
    assert row["token_hash"] == hashlib.sha256(token.encode()).hexdigest()
    assert row["token_hash"] != token
    assert token not in str(dict(row))
    assert row["revoked_at"] is None
    assert row["expires_at"] > datetime.now(UTC) + timedelta(days=6)
    assert row["user_id"] == r.json()["user"]["id"]


@pytest.mark.asyncio
async def test_two_logins_give_different_refresh_tokens(make_client, db):
    async with make_client(jwt_secret=SECRET) as client:
        await client.post("/api/auth/login", json=creds())
        await client.post("/api/auth/login", json=creds())
    rows = db("SELECT token_hash FROM refresh_tokens")
    assert len({r["token_hash"] for r in rows}) == 2


@pytest.mark.asyncio
async def test_login_writes_login_entry(make_client, db):
    async with make_client(jwt_secret=SECRET) as client:
        r = await client.post(
            "/api/auth/login", json=creds(), headers={"User-Agent": "pytest-agent"}
        )
    assert r.status_code == 200
    [e] = logbook(db)
    assert e["action"] == "LOGIN"
    assert e["success"] is True
    assert e["user_id"] == r.json()["user"]["id"]
    assert e["username"] == ADMIN_USERNAME
    assert e["user_agent"] == "pytest-agent"
    assert e["file_id"] is None


@pytest.mark.asyncio
async def test_mixed_case_username_logs_in(make_client, db):
    async with make_client(jwt_secret=SECRET) as client:
        r = await client.post("/api/auth/login", json=creds("AdMiN"))
    assert r.status_code == 200, r.text
    assert r.json()["user"]["username"] == ADMIN_USERNAME
    [e] = logbook(db)
    assert e["action"] == "LOGIN"
    assert e["username"] == ADMIN_USERNAME


@pytest.mark.asyncio
async def test_wrong_password_is_401_and_writes_login_failed(make_client, db):
    async with make_client(jwt_secret=SECRET) as client:
        r = await client.post("/api/auth/login", json=creds(password="nope"))
    assert_error(r, 401, "INVALID_CREDENTIALS")
    assert "set-cookie" not in r.headers
    [e] = logbook(db)
    assert e["action"] == "LOGIN_FAILED"
    assert e["success"] is False
    assert e["username"] == ADMIN_USERNAME
    assert e["user_id"] is not None
    assert db("SELECT * FROM refresh_tokens") == []


@pytest.mark.asyncio
async def test_unknown_user_is_401_and_logs_typed_name_without_user_id(make_client, db):
    async with make_client(jwt_secret=SECRET) as client:
        r = await client.post("/api/auth/login", json=creds("GhostUser", "whatever"))
    assert_error(r, 401, "INVALID_CREDENTIALS")
    [e] = logbook(db)
    assert e["action"] == "LOGIN_FAILED"
    assert e["success"] is False
    assert e["user_id"] is None
    assert e["username"] == "ghostuser"
    assert db("SELECT * FROM refresh_tokens") == []


@pytest.mark.asyncio
async def test_deactivated_account_is_401_even_with_right_password(make_client, db):
    async with make_client(jwt_secret=SECRET) as client:
        db("UPDATE users SET is_active = false WHERE username = :u", u=ADMIN_USERNAME)
        r = await client.post("/api/auth/login", json=creds())
    assert_error(r, 401, "INVALID_CREDENTIALS")
    assert "set-cookie" not in r.headers
    [e] = logbook(db)
    assert e["action"] == "LOGIN_FAILED"
    assert e["success"] is False
    assert db("SELECT * FROM refresh_tokens") == []


@pytest.mark.asyncio
async def test_all_failure_kinds_have_identical_message(make_client):
    async with make_client(jwt_secret=SECRET) as client:
        wrong = await client.post("/api/auth/login", json=creds(password="nope"))
        unknown = await client.post("/api/auth/login", json=creds("ghost", "nope"))
        assert wrong.json() == unknown.json()
        assert wrong.status_code == unknown.status_code == 401


@pytest.mark.asyncio
async def test_failed_login_does_not_write_login_entry_only_one_row(make_client, db):
    async with make_client(jwt_secret=SECRET) as client:
        await client.post("/api/auth/login", json=creds(password="nope"))
    assert [e["action"] for e in logbook(db)] == ["LOGIN_FAILED"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "logged_username"),
    [
        ({}, None),
        ({"username": "Admin"}, "admin"),
        ({"username": "admin\x00"}, None),
        ({"password": "x"}, None),
        ({"username": 5, "password": "x"}, None),
    ],
)
async def test_missing_or_non_string_fields_are_validation_error_and_log_login_failed(
    make_client, db, body, logged_username
):
    async with make_client(jwt_secret=SECRET) as client:
        r = await client.post("/api/auth/login", json=body)
    assert_error(r, 400, "VALIDATION_ERROR")
    assert "set-cookie" not in r.headers
    [e] = logbook(db)
    assert e["action"] == "LOGIN_FAILED"
    assert e["success"] is False
    assert e["user_id"] is None
    assert e["username"] == logged_username
    assert e["details"] == {"error": "VALIDATION_ERROR"}
    assert db("SELECT * FROM refresh_tokens") == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("content", "content_type"),
    [
        ('{"username": "admin",', "application/json"),
        (json.dumps(creds()), "text/plain"),  # what a cross-site HTML form can send
    ],
)
async def test_body_that_is_not_json_is_validation_error_and_logs_login_failed(
    make_client, db, content, content_type
):
    async with make_client(jwt_secret=SECRET) as client:
        r = await client.post(
            "/api/auth/login", content=content, headers={"Content-Type": content_type}
        )
    assert_error(r, 400, "VALIDATION_ERROR")
    assert "set-cookie" not in r.headers
    [e] = logbook(db)
    assert e["action"] == "LOGIN_FAILED"
    assert e["success"] is False
    assert e["username"] is None
    assert e["details"] == {"error": "VALIDATION_ERROR"}


DEEP = 1_000_000  # deeper than any JSON parser's recursion limit


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "content",
    [
        pytest.param("[" * DEEP, id="truncated"),
        pytest.param(
            json.dumps(creds())[:-1] + ', "extra": ' + "[" * DEEP + "]" * DEEP + "}",
            id="well-formed-inside-valid-login",
        ),
        # Deep enough to be odd, shallow enough to parse on some Pythons: then
        # validation rejects it; either way 400.
        pytest.param(
            '{"username": ' + "[" * 5_000 + "]" * 5_000 + ', "password": "x"}',
            id="deep-username",
        ),
    ],
)
async def test_deeply_nested_body_is_validation_error_and_logs_login_failed(
    make_client, db, content
):
    async with make_client(jwt_secret=SECRET) as client:
        r = await client.post("/api/auth/login", content=content, headers=JSON_HEADERS)
    assert_error(r, 400, "VALIDATION_ERROR")
    assert "set-cookie" not in r.headers
    [e] = logbook(db)
    assert e["action"] == "LOGIN_FAILED"
    assert e["success"] is False
    assert e["username"] is None
    assert e["details"] == {"error": "VALIDATION_ERROR"}
    assert db("SELECT * FROM refresh_tokens") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("username", ["admin\x00", "\ud800admin"])
async def test_username_postgres_cannot_store_is_401_and_logs_login_failed(
    make_client, db, username
):
    async with make_client(jwt_secret=SECRET) as client:
        wrong = await client.post("/api/auth/login", json=creds(password="nope"))
        r = await post_login(client, creds(username))
    assert_error(r, 401, "INVALID_CREDENTIALS")
    assert r.json() == wrong.json()
    assert "set-cookie" not in r.headers
    [_, e] = logbook(db)
    assert e["action"] == "LOGIN_FAILED"
    assert e["success"] is False
    assert e["user_id"] is None
    assert e["username"] is None
    assert e["details"] == {"error": "INVALID_CREDENTIALS"}
    assert db("SELECT * FROM refresh_tokens") == []


@pytest.mark.asyncio
async def test_password_with_unpaired_surrogate_is_401_and_logs_login_failed(make_client, db):
    async with make_client(jwt_secret=SECRET) as client:
        r = await post_login(client, creds(password=ADMIN_PASSWORD + "\ud800"))
    assert_error(r, 401, "INVALID_CREDENTIALS")
    assert "set-cookie" not in r.headers
    [e] = logbook(db)
    assert e["action"] == "LOGIN_FAILED"
    assert e["success"] is False
    assert e["user_id"] is not None
    assert e["username"] == ADMIN_USERNAME
    assert e["details"] == {"error": "INVALID_CREDENTIALS"}
    assert db("SELECT * FROM refresh_tokens") == []


@pytest.mark.asyncio
async def test_non_ascii_username_unknown_is_401(make_client):
    async with make_client(jwt_secret=SECRET) as client:
        r = await client.post("/api/auth/login", json=creds("Ünïcödé用户", "pw"))
    assert_error(r, 401, "INVALID_CREDENTIALS")


# --- access token rules (pure functions) --------------------------------------


def _decode(token: str, secret: str = SECRET) -> int:
    from app.auth.tokens import decode_access_token

    return decode_access_token(token, make_settings(jwt_secret=secret))


def _user(user_id: int = 7):
    from app.models import User

    return User(id=user_id, username="u", email="u@example.com", role="user")


def _claims(**over):
    now = int(time.time())
    c = {"sub": "7", "iat": now, "exp": now + 600}
    c.update(over)
    return c


def test_access_token_round_trip():
    from app.auth.tokens import create_access_token

    token = create_access_token(_user(7), make_settings(jwt_secret=SECRET))
    assert _decode(token) == 7
    header = jwt.get_unverified_header(token)
    assert header["alg"] == "HS256"
    claims = jwt.decode(token, SECRET, algorithms=["HS256"])
    assert claims["sub"] == "7"
    assert claims["exp"] - claims["iat"] == 15 * 60


def _invalid():
    from app.auth.tokens import InvalidAccessToken

    return pytest.raises(InvalidAccessToken)


def test_tampered_payload_is_rejected():
    token = jwt.encode(_claims(), SECRET, algorithm="HS256")
    head, payload, sig = token.split(".")
    forged = jwt.encode(_claims(sub="1"), SECRET, algorithm="HS256").split(".")[1]
    assert forged != payload
    with _invalid():
        _decode(f"{head}.{forged}.{sig}")


def test_alg_none_is_rejected():
    token = jwt.encode(_claims(), None, algorithm="none")
    with _invalid():
        _decode(token)


def test_other_hmac_algorithm_is_rejected():
    token = jwt.encode(_claims(), SECRET, algorithm="HS512")
    with _invalid():
        _decode(token)


def test_wrong_secret_is_rejected():
    token = jwt.encode(_claims(), "another-secret-also-longer-than-32-bytes!", algorithm="HS256")
    with _invalid():
        _decode(token)


def test_expired_token_is_rejected():
    now = int(time.time())
    token = jwt.encode(_claims(iat=now - 1000, exp=now - 10), SECRET, algorithm="HS256")
    with _invalid():
        _decode(token)


def test_token_without_exp_is_rejected():
    c = _claims()
    del c["exp"]
    with _invalid():
        _decode(jwt.encode(c, SECRET, algorithm="HS256"))


def test_garbage_is_rejected():
    with _invalid():
        _decode("not-a-jwt")


def test_refresh_token_hash_is_sha256_hex():
    from app.auth.tokens import hash_refresh_token

    assert hash_refresh_token("abc") == hashlib.sha256(b"abc").hexdigest()
