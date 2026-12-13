"""Schema (spec §11, contracts §2): migration, roles, indexes and rules the database enforces."""

import asyncio
import uuid
from typing import Any

import pytest
from pytest_alembic import MigrationContext
from pytest_alembic import tests as alembic_tests
from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from docintel.config import get_settings
from docintel.db import session as db_session
from docintel.db.session import make_engine, session_scope


@pytest.mark.integration
def test_migration_up_down_up(alembic_runner: MigrationContext) -> None:
    alembic_runner.migrate_up_to("head")
    alembic_runner.migrate_down_to("base")
    alembic_runner.migrate_up_to("head")


@pytest.mark.integration
def test_models_match_migration(alembic_runner: MigrationContext) -> None:
    alembic_tests.test_model_definitions_match_ddl(alembic_runner)


@pytest.mark.integration
def test_audit_and_corrections_are_append_only(app_conn: Connection) -> None:
    for table in ("audit_log", "corrections"):
        with pytest.raises(ProgrammingError, match="permission denied"):
            app_conn.execute(text(f"UPDATE {table} SET id = id"))  # noqa: S608
        with pytest.raises(ProgrammingError, match="permission denied"):
            app_conn.execute(text(f"DELETE FROM {table}"))  # noqa: S608


@pytest.mark.integration
def test_app_cannot_create_tables_or_truncate(app_conn: Connection) -> None:
    with pytest.raises(ProgrammingError, match="permission denied"):
        app_conn.execute(text("CREATE TABLE intruder (id int)"))
    for table in ("files", "audit_log"):
        with pytest.raises(ProgrammingError, match="permission denied"):
            app_conn.execute(text(f"TRUNCATE {table} CASCADE"))


@pytest.mark.integration
def test_search_indexes_exist(owner_conn: Connection) -> None:
    names = {
        r[0]
        for r in owner_conn.execute(
            text("SELECT indexname FROM pg_indexes WHERE tablename='invoices'")
        )
    }
    assert {"ix_invoices_bm25", "ix_invoices_embedding_hnsw", "ix_invoices_number_trgm"} <= names


@pytest.mark.integration
def test_other_indexes_exist(owner_conn: Connection) -> None:
    rows = owner_conn.execute(text("SELECT indexname, indexdef FROM pg_indexes"))
    defs = {name: d for name, d in rows}
    for name in ("ix_invoices_supplier_trgm", "ix_invoices_invoice_date", "ix_invoices_total"):
        assert name in defs
    assert "bm25" in defs["ix_invoices_bm25"] and "english" in defs["ix_invoices_bm25"]
    assert "halfvec_cosine_ops" in defs["ix_invoices_embedding_hnsw"]
    assert "UNIQUE" in defs["ix_files_sha256"] and "deleted_at IS NULL" in defs["ix_files_sha256"]


def _file(conn: Connection, sha: str) -> uuid.UUID:
    row = conn.execute(
        text(
            "INSERT INTO files (sha256, original_name, size_bytes, blob_prefix)"
            " VALUES (:sha, 'a.pdf', 10, 'files/x') RETURNING id"
        ),
        {"sha": sha},
    )
    return uuid.UUID(str(row.scalar_one()))


def _invoice(conn: Connection, file_id: uuid.UUID) -> uuid.UUID:
    doc = conn.execute(
        text("INSERT INTO documents (file_id, page_from, page_to) VALUES (:f, 1, 1) RETURNING id"),
        {"f": file_id},
    ).scalar_one()
    return uuid.UUID(
        str(
            conn.execute(
                text("INSERT INTO invoices (document_id, total) VALUES (:d, 12.5) RETURNING id"),
                {"d": doc},
            ).scalar_one()
        )
    )


def _sha() -> str:
    return uuid.uuid4().hex * 2


@pytest.mark.integration
def test_sha256_is_unique_among_live_files(app_conn: Connection) -> None:
    sha = _sha()
    first = _file(app_conn, sha)
    with pytest.raises(IntegrityError, match="ix_files_sha256"):
        _file(app_conn, sha)
    # The contract's upload path: INSERT ... ON CONFLICT resolves the duplicate.
    clash = app_conn.execute(
        text(
            "INSERT INTO files (sha256, original_name, size_bytes, blob_prefix)"
            " VALUES (:sha, 'b.pdf', 10, 'files/y')"
            " ON CONFLICT (sha256) WHERE deleted_at IS NULL DO NOTHING RETURNING id"
        ),
        {"sha": sha},
    )
    assert clash.first() is None
    app_conn.execute(text("UPDATE files SET deleted_at = now() WHERE id = :id"), {"id": first})
    assert _file(app_conn, sha) != first  # an erased file's bytes may be uploaded again


@pytest.mark.integration
def test_file_defaults_and_updated_at(app_conn: Connection) -> None:
    fid = _file(app_conn, _sha())
    q = text("SELECT status, run_no, created_at, updated_at FROM files WHERE id = :id")
    status, run_no, created, updated = app_conn.execute(q, {"id": fid}).one()
    assert (status, run_no, created) == ("uploaded", 1, updated)
    app_conn.execute(text("UPDATE files SET status = 'processing' WHERE id = :id"), {"id": fid})
    assert app_conn.execute(q, {"id": fid}).one().updated_at > updated


@pytest.mark.integration
def test_invoice_version_compare_and_swap(app_conn: Connection) -> None:
    inv = _invoice(app_conn, _file(app_conn, _sha()))
    cas = text(
        "UPDATE invoices SET version = version + 1, search_text = 'acme consulting',"
        " embedding = :e WHERE id = :id AND version = :v"
    )
    args: dict[str, Any] = {"id": inv, "v": 1, "e": "[" + ",".join(["0.1"] * 1024) + "]"}
    assert app_conn.execute(cas, args).rowcount == 1
    assert app_conn.execute(cas, args).rowcount == 0  # stale version: the API answers 409
    row = app_conn.execute(
        text("SELECT version, review_status, needs_review FROM invoices WHERE id = :id"),
        {"id": inv},
    ).one()
    assert tuple(row) == (2, "needs_review", True)


@pytest.mark.integration
def test_validation_issue_severities(app_conn: Connection) -> None:
    inv = _invoice(app_conn, _file(app_conn, _sha()))
    insert = text(
        "INSERT INTO validation_issues (invoice_id, code, severity, message)"
        " VALUES (:i, 'c', :s, 'm')"
    )
    for severity in ("error", "warning", "info"):  # info: lines_tax_inclusive (spec §8)
        app_conn.execute(insert, {"i": inv, "s": severity})
    with pytest.raises(IntegrityError, match="severity"):
        app_conn.execute(insert, {"i": inv, "s": "fatal"})


@pytest.mark.integration
def test_erase_corrections_is_the_only_delete_path(app_conn: Connection) -> None:
    """R36: erasure removes corrections (they hold field values); plain DELETE stays denied."""
    erased, kept = uuid.uuid4(), uuid.uuid4()
    insert = text(
        "INSERT INTO corrections (invoice_id, field_path, old_value, new_value)"
        " VALUES (:i, 'total', '1', '2')"
    )
    for inv in (erased, erased, kept):
        app_conn.execute(insert, {"i": inv})
    with pytest.raises(ProgrammingError, match="permission denied"):
        app_conn.execute(text("DELETE FROM corrections WHERE invoice_id = :i"), {"i": erased})
    n = app_conn.execute(text("SELECT erase_corrections(ARRAY[:i]::uuid[])"), {"i": erased})
    assert n.scalar_one() == 2
    left = text(
        "SELECT invoice_id, count(*) FROM corrections WHERE invoice_id IN (:a, :b) GROUP BY 1"
    )
    assert dict(app_conn.execute(left, {"a": erased, "b": kept}).all()) == {kept: 1}


@pytest.mark.integration
def test_every_foreign_key_has_a_leading_index(owner_conn: Connection) -> None:
    unindexed = owner_conn.execute(
        text(
            "SELECT c.conrelid::regclass::text || '.' || a.attname FROM pg_constraint c"
            " JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]"
            " WHERE c.contype = 'f' AND c.connamespace = 'public'::regnamespace"
            " AND NOT EXISTS (SELECT 1 FROM pg_index i"
            "   WHERE i.indrelid = c.conrelid AND i.indkey[0] = c.conkey[1])"
        )
    ).scalars()
    assert sorted(unindexed) == []


@pytest.mark.integration
def test_erase_corrections_spares_live_invoices(app_conn: Connection) -> None:
    inv = _invoice(app_conn, _file(app_conn, _sha()))
    app_conn.execute(
        text("INSERT INTO corrections (invoice_id, field_path) VALUES (:i, 'total')"), {"i": inv}
    )
    erased = app_conn.execute(text("SELECT erase_corrections(ARRAY[:i]::uuid[])"), {"i": inv})
    assert erased.scalar_one() == 0
    left = text("SELECT count(*) FROM corrections WHERE invoice_id = :i")
    assert app_conn.execute(left, {"i": inv}).scalar_one() == 1


@pytest.mark.integration
def test_erasure_removes_corrections_and_keeps_audit(app_conn: Connection) -> None:
    """R36 erasure order: delete the file (cascades to the invoice), then erase_corrections."""
    fid = _file(app_conn, _sha())
    inv = _invoice(app_conn, fid)
    app_conn.execute(
        text("INSERT INTO line_items (invoice_id, position, amount) VALUES (:i, 1, 12.5)"),
        {"i": inv},
    )
    app_conn.execute(
        text(
            "INSERT INTO corrections (invoice_id, field_path, old_value, new_value, user_id)"
            " VALUES (:i, 'total', '12.5', '13.5', :u)"
        ),
        {"i": inv, "u": uuid.uuid4()},
    )
    app_conn.execute(
        text("INSERT INTO audit_log (action, object_type, object_id) VALUES ('x', 'invoice', :i)"),
        {"i": inv},
    )
    app_conn.execute(text("DELETE FROM files WHERE id = :f"), {"f": fid})
    for table in ("invoices", "documents"):
        q = text(f"SELECT count(*) FROM {table} WHERE id = :i")  # noqa: S608
        n = app_conn.execute(q, {"i": inv})
        assert n.scalar_one() == 0
    n = app_conn.execute(text("SELECT count(*) FROM line_items WHERE invoice_id = :i"), {"i": inv})
    assert n.scalar_one() == 0
    erased = app_conn.execute(text("SELECT erase_corrections(ARRAY[:i]::uuid[])"), {"i": inv})
    assert erased.scalar_one() == 1
    for table, want in (("corrections", 0), ("audit_log", 1)):
        col = "invoice_id" if table == "corrections" else "object_id"
        q = text(f"SELECT count(*) FROM {table} WHERE {col} = :i")  # noqa: S608
        assert app_conn.execute(q, {"i": inv}).scalar_one() == want


@pytest.mark.integration
def test_session_scope_commits_and_rolls_back(migrated: None, app_url: str) -> None:
    key = f"test-{uuid.uuid4()}"
    insert = text("INSERT INTO rate_counters (key, window_start, count) VALUES (:k, now(), 1)")
    count = text("SELECT count(*) FROM rate_counters WHERE key LIKE :k")

    async def run() -> int:
        engine = make_engine(app_url)
        maker = async_sessionmaker(engine, class_=AsyncSession)
        async with session_scope(maker) as s:
            await s.execute(insert, {"k": key})
        with pytest.raises(RuntimeError):
            async with session_scope(maker) as s:
                await s.execute(insert, {"k": key + "-rolled-back"})
                raise RuntimeError
        async with session_scope(maker) as s:
            n = (await s.execute(count, {"k": key + "%"})).scalar_one()
        await engine.dispose()
        return int(n)

    assert asyncio.run(run()) == 1


def _user(conn: Connection, email: str) -> uuid.UUID:
    q = text("INSERT INTO users (email, role) VALUES (:e, 'viewer') RETURNING id")
    return uuid.UUID(str(conn.execute(q, {"e": email}).scalar_one()))


@pytest.mark.integration
def test_email_is_unique_case_insensitively(app_conn: Connection) -> None:
    local = uuid.uuid4().hex
    _user(app_conn, f"a{local}@x.test")
    with pytest.raises(IntegrityError, match="ix_users_email_lower"):
        _user(app_conn, f"A{local}@x.test")


@pytest.mark.integration
def test_search_requests(app_conn: Connection) -> None:
    """R42: the API inserts a pending request, the worker fills it; rows go with their user."""
    uid = _user(app_conn, f"s-{uuid.uuid4().hex}@x.test")
    insert = text(
        "INSERT INTO search_requests (user_id, query, today, status)"
        " VALUES (:u, 'acme last month', '2026-12-13', :s) RETURNING id"
    )
    rid = app_conn.execute(
        text(
            "INSERT INTO search_requests (user_id, query, today)"
            " VALUES (:u, 'acme last month', '2026-12-13') RETURNING id"
        ),
        {"u": uid},
    ).scalar_one()
    row = app_conn.execute(
        text("SELECT status, result, created_at FROM search_requests WHERE id = :id"),
        {"id": rid},
    ).one()
    assert (row.status, row.result) == ("pending", None) and row.created_at is not None
    for status in ("done", "failed"):
        app_conn.execute(insert, {"u": uid, "s": status})
    with pytest.raises(IntegrityError, match="search_requests_status_check"):
        app_conn.execute(insert, {"u": uid, "s": "running"})
    app_conn.execute(
        text("UPDATE search_requests SET status = 'done', result = '{\"q\": 1}' WHERE id = :id"),
        {"id": rid},
    )
    app_conn.execute(text("DELETE FROM search_requests WHERE id = :id"), {"id": rid})
    app_conn.execute(text("DELETE FROM users WHERE id = :u"), {"u": uid})
    left = app_conn.execute(
        text("SELECT count(*) FROM search_requests WHERE user_id = :u"), {"u": uid}
    )
    assert left.scalar_one() == 0


@pytest.mark.integration
def test_invoice_ids_are_uuidv7(owner_conn: Connection) -> None:
    """R37: the duplicate "original" is the smallest id, so ids must be time-ordered uuidv7."""
    default = owner_conn.execute(
        text(
            "SELECT column_default FROM information_schema.columns"
            " WHERE table_name = 'invoices' AND column_name = 'id'"
        )
    ).scalar_one()
    assert default == "uuidv7()"
    inv = _invoice(owner_conn, _file(owner_conn, _sha()))
    assert inv.version == 7


def test_pool_sizes_come_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(db_session, "create_async_engine", lambda url, **kw: seen.update(kw))
    monkeypatch.setenv("DB_POOL_SIZE", "3")
    monkeypatch.setenv("DB_MAX_OVERFLOW", "4")
    get_settings.cache_clear()
    try:
        make_engine("postgresql+psycopg://x@127.0.0.1:1/x")
    finally:
        get_settings.cache_clear()
    assert (seen["pool_size"], seen["max_overflow"]) == (3, 4)
