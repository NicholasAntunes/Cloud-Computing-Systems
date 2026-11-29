"""PR 1 (task 8): one Alembic head; refresh_tokens and file_permissions as in PLAN §6."""

from __future__ import annotations

from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError

API_DIR = Path(__file__).resolve().parent.parent
LOGBOOK_REVISION = "5202f4fa30a3"


def script_directory() -> ScriptDirectory:
    config = Config(str(API_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(API_DIR / "migrations"))
    return ScriptDirectory.from_config(config)


def test_alembic_has_exactly_one_head():
    assert len(script_directory().get_heads()) == 1


def test_a_migration_follows_the_logbook_migration():
    children = [
        s for s in script_directory().walk_revisions() if s.down_revision == LOGBOOK_REVISION
    ]
    assert len(children) == 1


def test_the_head_is_the_migration_after_logbook():
    scripts = script_directory()
    head = scripts.get_revision(scripts.get_current_head())
    assert head.down_revision == LOGBOOK_REVISION


def test_migration_text_creates_both_tables():
    scripts = script_directory()
    head = scripts.get_revision(scripts.get_current_head())
    source = Path(head.path).read_text()
    assert "refresh_tokens" in source
    assert "file_permissions" in source


def test_refresh_tokens_has_plan_columns(db_engine):
    cols = {c["name"] for c in inspect(db_engine).get_columns("refresh_tokens")}
    assert {"id", "user_id", "token_hash", "issued_at", "expires_at", "revoked_at"} <= cols


def test_refresh_tokens_token_hash_is_unique(db_engine):
    insp = inspect(db_engine)
    unique_sets = [set(u["column_names"]) for u in insp.get_unique_constraints("refresh_tokens")]
    unique_sets += [
        set(i["column_names"]) for i in insp.get_indexes("refresh_tokens") if i["unique"]
    ]
    assert {"token_hash"} in unique_sets


def test_refresh_tokens_user_id_is_indexed(db_engine):
    indexed = [i["column_names"] for i in inspect(db_engine).get_indexes("refresh_tokens")]
    assert ["user_id"] in indexed


def test_refresh_tokens_user_id_references_users(db_engine):
    fks = inspect(db_engine).get_foreign_keys("refresh_tokens")
    assert any(
        fk["constrained_columns"] == ["user_id"] and fk["referred_table"] == "users" for fk in fks
    )


def test_file_permissions_has_plan_columns(db_engine):
    cols = {c["name"] for c in inspect(db_engine).get_columns("file_permissions")}
    assert {"file_id", "user_id", "can_read", "can_update"} <= cols


def test_file_permissions_primary_key_is_file_and_user(db_engine):
    pk = inspect(db_engine).get_pk_constraint("file_permissions")
    assert pk["constrained_columns"] == ["file_id", "user_id"]


def test_file_permissions_foreign_keys(db_engine):
    fks = inspect(db_engine).get_foreign_keys("file_permissions")
    targets = {(tuple(fk["constrained_columns"]), fk["referred_table"]) for fk in fks}
    assert targets == {(("file_id",), "files"), (("user_id",), "users")}


FILE_ID = "11111111-1111-1111-1111-111111111111"


def seed_user_and_file(db) -> int:
    db(
        "INSERT INTO users (username, email, password_hash, role, is_active) "
        "VALUES ('owner', 'o@example.com', 'x', 'user', true)"
    )
    uid = db("SELECT id FROM users WHERE username = 'owner'")[0]["id"]
    db(
        "INSERT INTO files (id, owner_id, name, content_type, current_version) "
        "VALUES (:f, :u, 'a.txt', 'text/plain', 1)",
        f=FILE_ID,
        u=uid,
    )
    return uid


def test_duplicate_file_permission_for_same_file_and_user_is_rejected(db):
    uid = seed_user_and_file(db)
    sql = "INSERT INTO file_permissions VALUES (:f, :u, true, false)"
    db(sql, f=FILE_ID, u=uid)
    with pytest.raises(IntegrityError):
        db(sql, f=FILE_ID, u=uid)


def test_duplicate_refresh_token_hash_is_rejected(db):
    uid = seed_user_and_file(db)
    sql = (
        "INSERT INTO refresh_tokens (user_id, token_hash, expires_at) "
        "VALUES (:u, :h, now() + interval '7 days')"
    )
    db(sql, u=uid, h="a" * 64)
    with pytest.raises(IntegrityError):
        db(sql, u=uid, h="a" * 64)


def test_refresh_token_defaults_to_not_revoked_with_issue_time(db):
    uid = seed_user_and_file(db)
    db(
        "INSERT INTO refresh_tokens (user_id, token_hash, expires_at) "
        "VALUES (:u, :h, now() + interval '7 days')",
        u=uid,
        h="b" * 64,
    )
    row = db("SELECT issued_at, revoked_at FROM refresh_tokens")[0]
    assert row["issued_at"] is not None
    assert row["revoked_at"] is None
