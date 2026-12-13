"""Invoices, review, history, stats and metrics API (Task 21a); erasure, page images,
reconciliation, config and retention (Task 21b). Against the real schema and blob store.

The app commits, so every test seeds its own file/document/invoice rows through the app role and
removes them afterwards (corrections through erase_corrections; audit rows stay, IDs only).
Callers authenticate with bearer API keys (exempt from the Origin check). The embedder is faked.
The brief's async tests are kept verbatim in their assertions, driven through TestClient."""

import asyncio
import hashlib
import json
import os
import secrets
import time
from collections.abc import AsyncIterator, Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from docintel import blob, cli, runtime
from docintel.api import erasure
from docintel.api.app import create_app
from docintel.api.stats import compute_stats
from docintel.clients import embed as embed_client
from docintel.config import get_settings
from docintel.db.session import get_sessionmaker
from docintel.errors import TransientError
from docintel.pipeline.ground import normalize_number, normalize_supplier
from docintel.validation.rules import lock_duplicate_key

pytestmark = pytest.mark.integration
REPO = Path(__file__).resolve().parents[4]
S3_PORT = os.environ.get("DOCINTEL_TEST_S3_PORT", "58333")


def _clear_caches() -> None:
    get_settings.cache_clear()
    get_sessionmaker.cache_clear()


class FakeEmbedder:
    def __init__(self) -> None:
        self.down = False
        self.calls = 0

    async def __call__(self, inputs: Any, timeout: float | None = None) -> list[list[float]]:
        self.calls += 1
        if self.down:
            raise TransientError("embed_unavailable")
        return [[1.0] + [0.0] * 1023 for _ in inputs]


@pytest.fixture
def embedder(monkeypatch: pytest.MonkeyPatch) -> FakeEmbedder:
    f = FakeEmbedder()
    monkeypatch.setattr(embed_client, "post_embed", f)
    return f


@pytest.fixture
def app(
    app_url: str,
    migrated: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    embedder: FakeEmbedder,
) -> Iterator[FastAPI]:
    monkeypatch.setenv("DATABASE_URL", app_url)
    # The test project's blob store (erasure and page images need it; R43 port variable).
    monkeypatch.setenv("S3_ENDPOINT", f"http://127.0.0.1:{S3_PORT}")
    for name in ("s3_access_key", "s3_secret_key", "master_key"):
        monkeypatch.setenv(f"{name.upper()}_FILE", str(REPO / "secrets" / name))
    secret = tmp_path / "session_secret"
    secret.write_text(secrets.token_urlsafe(48))
    monkeypatch.setenv("SESSION_SECRET_FILE", str(secret))
    _clear_caches()
    yield create_app()
    _clear_caches()


@pytest.fixture
def make_client(app: FastAPI, app_conn: Connection) -> Iterator[Callable[[str], TestClient]]:
    """A TestClient authenticated by a fresh user's API key with the given role."""
    users: list[UUID] = []
    clients: list[TestClient] = []

    def make(role: str) -> TestClient:
        uid = app_conn.execute(
            text("INSERT INTO users (email, role) VALUES (:e, :r) RETURNING id"),
            {"e": f"t21-{uuid4().hex[:12]}@example.test", "r": role},
        ).scalar_one()
        key = "dk_" + "A" * 11 + uuid4().hex
        app_conn.execute(
            text("INSERT INTO api_keys (key_sha256, user_id, name) VALUES (:h, :u, 't')"),
            {"h": hashlib.sha256(key.encode()).hexdigest(), "u": uid},
        )
        users.append(uid)
        c = TestClient(
            app, base_url="https://testserver", headers={"Authorization": f"Bearer {key}"}
        )
        c.__enter__()
        c.user_id = uid  # type: ignore[attr-defined]
        clients.append(c)
        return c

    yield make
    for c in clients:
        c.__exit__(None, None, None)
    for uid in users:
        app_conn.execute(text("DELETE FROM users WHERE id = :i"), {"i": uid})


@pytest.fixture
def reviewer(make_client: Callable[[str], TestClient]) -> TestClient:
    return make_client("reviewer")


@pytest.fixture
def viewer(make_client: Callable[[str], TestClient]) -> TestClient:
    return make_client("viewer")


@pytest.fixture
def admin(make_client: Callable[[str], TestClient]) -> TestClient:
    return make_client("admin")


@pytest.fixture
def anonymous(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app, base_url="https://testserver") as c:
        yield c


def _meta(conf: float = 0.95, source: str = "model", **kw: Any) -> dict[str, Any]:
    return {
        "confidence": conf,
        "source": source,
        "evidence": [{"line_id": "p1l4", "page_no": 1, "bbox": [10, 20, 30, 40]}],
        "raw_text": "x",
        "signals": {},
        "rejected": None,
        "notes": [],
    } | kw


BASE: dict[str, Any] = {
    "invoice_number": "INV-1001",
    "invoice_date": date(2026, 3, 4),
    "supplier_name": "Acme Corp",
    "customer_name": "Initech",
    "subtotal": Decimal("100.00"),
    "tax": Decimal("15.00"),
    "total": Decimal("115.00"),
    "currency": "EUR",
}


@pytest.fixture
def seed(app_conn: Connection) -> Iterator[Callable[..., SimpleNamespace]]:
    """Insert file -> document (2 pages) -> invoice (+ lines, issues); deleted afterwards."""
    files: list[UUID] = []
    invoices: list[UUID] = []

    def make(
        lines: list[tuple[str, str | None, str | None, str | None]] = (),  # type: ignore[assignment]
        issues: list[tuple[str, str, str | None]] = (),  # type: ignore[assignment]
        meta: dict[str, Any] | None = None,
        review_status: str = "needs_review",
        **fields: Any,
    ) -> SimpleNamespace:
        v = BASE | {"invoice_number": f"INV-{uuid4().hex[:8]}"} | fields
        fid = app_conn.execute(
            text(
                "INSERT INTO files (sha256, original_name, size_bytes, blob_prefix, status) "
                "VALUES (:h, 'x.pdf', 1, 'p', 'completed') RETURNING id"
            ),
            {"h": uuid4().hex + uuid4().hex},
        ).scalar_one()
        files.append(fid)
        for n in (1, 2):
            app_conn.execute(
                text(
                    "INSERT INTO pages (file_id, page_no, source, width, height, lines) "
                    "VALUES (:f, :n, 'text_layer', 1240, 1754, '[]')"
                ),
                {"f": fid, "n": n},
            )
        did = app_conn.execute(
            text(
                "INSERT INTO documents (file_id, page_from, page_to, doc_type, status) "
                "VALUES (:f, 1, 2, 'invoice', 'completed') RETURNING id"
            ),
            {"f": fid},
        ).scalar_one()
        sn, nn = v["supplier_name"], v["invoice_number"]
        iid = app_conn.execute(
            text(
                "INSERT INTO invoices (document_id, document_type, invoice_number, invoice_date, "
                "supplier_name, customer_name, subtotal, tax, total, currency, supplier_norm, "
                "number_norm, field_meta, review_status, needs_review) VALUES (:d, 'invoice', "
                ":invoice_number, :invoice_date, :supplier_name, :customer_name, :subtotal, :tax, "
                ":total, :currency, :sn, :nn, CAST(:fm AS jsonb), :rs, :nr) RETURNING id"
            ),
            v
            | {
                "d": did,
                "sn": sn and normalize_supplier(sn),
                "nn": nn and normalize_number(nn),
                "fm": json.dumps(meta if meta is not None else {"total": _meta()}),
                "rs": review_status,
                "nr": bool(issues),
            },
        ).scalar_one()
        invoices.append(iid)
        for pos, (desc, q, p, a) in enumerate(lines, 1):
            app_conn.execute(
                text(
                    "INSERT INTO line_items (invoice_id, position, description, quantity, "
                    "unit_price, amount, meta) VALUES (:i, :pos, :d, :q, :p, :a, :m)"
                ),
                {
                    "i": iid,
                    "pos": pos,
                    "d": desc,
                    "q": q and Decimal(q),
                    "p": p and Decimal(p),
                    "a": a and Decimal(a),
                    "m": json.dumps({"evidence": [], "notes": [], "confidence": 0.9}),
                },
            )
        for code, sev, field in issues:
            app_conn.execute(
                text(
                    "INSERT INTO validation_issues (invoice_id, code, severity, field, message, "
                    "details) VALUES (:i, :c, :s, :f, :c, '{}')"
                ),
                {"i": iid, "c": code, "s": sev, "f": field},
            )
        return SimpleNamespace(id=iid, file_id=fid, document_id=did, invoice_number=nn)

    yield make
    for fid in files:  # invoices first: erase_corrections only touches deleted invoices
        app_conn.execute(text("DELETE FROM files WHERE id = :f"), {"f": fid})
    app_conn.execute(text("SELECT erase_corrections(CAST(:ids AS uuid[]))"), {"ids": invoices})


@pytest.fixture
def invoice(seed: Callable[..., SimpleNamespace]) -> SimpleNamespace:
    return seed()


@pytest.fixture
def invoice_with_totals_mismatch(seed: Callable[..., SimpleNamespace]) -> SimpleNamespace:
    return seed(total=Decimal("115.05"), issues=[("totals_mismatch", "warning", "total")])


@pytest.fixture
def invoice_missing_number(seed: Callable[..., SimpleNamespace]) -> SimpleNamespace:
    return seed(invoice_number=None, issues=[("missing_field", "error", "invoice_number")])


def codes(body: dict[str, Any]) -> list[str]:
    return [i["code"] for i in body["issues"]]


# --- the brief's tests (sync TestClient; assertions as in the brief) -------------------------


def test_correction_is_audited_and_revalidated(
    reviewer: TestClient, invoice_with_totals_mismatch: SimpleNamespace, app_conn: Connection
) -> None:
    inv = invoice_with_totals_mismatch
    r = reviewer.patch(
        f"/api/v1/invoices/{inv.id}",
        headers={"If-Match": "1"},
        json={"fields": {"total": "115.00"}},
    )
    body = r.json()
    assert r.status_code == 200 and body["version"] == 2 and "totals_mismatch" not in codes(body)
    assert body["field_meta"]["total"] == {
        **body["field_meta"]["total"],
        "source": "human",
        "confidence": 1.0,
    }
    h = reviewer.get(f"/api/v1/invoices/{inv.id}/history").json()["corrections"][0]
    assert (h["field_path"], h["old_value"], h["new_value"]) == ("total", "115.05", "115.00")
    # beyond the brief: evidence kept, one audit row (ids only), re-indexed
    assert body["field_meta"]["total"]["evidence"] == _meta()["evidence"]
    n = app_conn.execute(
        text("SELECT count(*) FROM audit_log WHERE action = 'invoice.correct' AND object_id = :i"),
        {"i": inv.id},
    ).scalar_one()
    assert n == 1
    row = app_conn.execute(
        text("SELECT search_text, embedding IS NOT NULL FROM invoices WHERE id = :i"),
        {"i": inv.id},
    ).one()
    assert row[0] and "Acme Corp" in row[0] and row[1]


def test_stale_and_missing_version(reviewer: TestClient, invoice: SimpleNamespace) -> None:
    r = reviewer.patch(
        f"/api/v1/invoices/{invoice.id}", headers={"If-Match": "0"}, json={"fields": {}}
    )
    assert r.status_code == 409 and r.json() == {"code": "version_conflict"}
    r = reviewer.patch(f"/api/v1/invoices/{invoice.id}", json={"fields": {}})
    assert r.status_code == 428 and r.json() == {"code": "precondition_required"}


def test_cannot_approve_with_open_error(
    reviewer: TestClient, invoice_missing_number: SimpleNamespace
) -> None:
    # R45: approve needs If-Match like PATCH (the brief's call predates the ruling)
    r = reviewer.post(
        f"/api/v1/invoices/{invoice_missing_number.id}/approve", headers={"If-Match": "1"}
    )
    assert r.status_code == 409 and r.json() == {"code": "open_errors"}


def test_viewer_cannot_correct(viewer: TestClient, invoice: SimpleNamespace) -> None:
    r = viewer.patch(
        f"/api/v1/invoices/{invoice.id}", headers={"If-Match": "1"}, json={"fields": {"total": "1"}}
    )
    assert r.status_code == 403


# --- reads ----------------------------------------------------------------------------------


def test_detail_shape(viewer: TestClient, seed: Callable[..., SimpleNamespace]) -> None:
    inv = seed(
        lines=[("Widget", "2", "10.50", "21.00")],
        issues=[("low_confidence", "warning", "total")],
    )
    body = viewer.get(f"/api/v1/invoices/{inv.id}").json()
    assert body["id"] == str(inv.id) and body["file_id"] == str(inv.file_id)
    assert (body["subtotal"], body["tax"], body["total"]) == ("100.00", "15.00", "115.00")
    assert body["invoice_date"] == "2026-03-04" and body["version"] == 1
    assert body["review_threshold"] == get_settings().REVIEW_THRESHOLD
    assert body["document"] == {
        "id": str(inv.document_id),
        "file_id": str(inv.file_id),
        "page_from": 1,
        "page_to": 2,
        "doc_type": "invoice",
    }
    assert body["pages"] == [
        {"page_no": 1, "width": 1240, "height": 1754, "source": "text_layer", "engine": None},
        {"page_no": 2, "width": 1240, "height": 1754, "source": "text_layer", "engine": None},
    ]
    [line] = body["line_items"]
    assert (line["position"], line["quantity"], line["unit_price"], line["amount"]) == (
        1,
        "2.00",
        "10.50",
        "21.00",
    )
    assert line["meta"]["confidence"] == 0.9
    [issue] = body["issues"]
    assert issue["severity"] == "warning" and issue["resolved_at"] is None
    assert body["issue_counts"] == {"error": 0, "warning": 1, "info": 0}
    assert body["field_meta"]["total"]["source"] == "model"
    r = viewer.get(f"/api/v1/invoices/{uuid4()}")
    assert r.status_code == 404 and r.json() == {"code": "not_found"}


def test_list_filters(viewer: TestClient, seed: Callable[..., SimpleNamespace]) -> None:
    a = seed(supplier_name="Zygote Widgets Ltd", invoice_date=date(2026, 1, 10))
    b = seed(
        supplier_name="Zygote Widgets Ltd",
        invoice_date=date(2026, 2, 10),
        issues=[("missing_field", "error", "currency"), ("x", "info", None)],
        review_status="approved",
    )

    def ids(q: str) -> list[str]:
        r = viewer.get(f"/api/v1/invoices?supplier=zygote widgets{q}")
        assert r.status_code == 200
        return [i["id"] for i in r.json()["items"]]

    assert ids("") == [str(b.id), str(a.id)]  # newest first
    assert ids("&needs_review=true") == [str(b.id)]
    assert ids("&review_status=needs_review") == [str(a.id)]
    assert ids("&date_from=2026-02-01") == [str(b.id)]
    assert ids("&date_to=2026-01-31") == [str(a.id)]
    assert ids(f"&file_id={a.file_id}") == [str(a.id)]
    body = viewer.get(f"/api/v1/invoices?file_id={b.file_id}").json()
    assert body["total"] == 1
    [item] = body["items"]
    assert item["issue_counts"] == {"error": 1, "warning": 0, "info": 1}
    assert item["total"] == "115.00" and item["review_status"] == "approved"
    assert "line_items" not in item
    assert viewer.get("/api/v1/invoices?limit=101").status_code == 422
    assert len(viewer.get("/api/v1/invoices?supplier=zygote widgets&limit=1").json()["items"]) == 1


# --- PATCH ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("total", "abc"),
        ("total", "NaN"),
        ("total", "Infinity"),
        ("total", "1e30"),
        ("total", "1.23456"),
        ("total", "123456789012345.00"),
        ("invoice_date", "2026-13-01"),
        ("invoice_date", "04/03/2026"),
        ("currency", "XYZ"),
        ("currency", "EURO"),
        ("supplier_name", "bad\x00name"),
        ("document_type", "invoice"),
        ("bogus", "1"),
    ],
)
def test_invalid_values_are_422(
    reviewer: TestClient, invoice: SimpleNamespace, field: str, value: str
) -> None:
    r = reviewer.patch(
        f"/api/v1/invoices/{invoice.id}", headers={"If-Match": "1"}, json={"fields": {field: value}}
    )
    where = field if field in BASE else "fields"  # unknown names are not echoed
    assert r.status_code == 422 and r.json() == {"code": "invalid_value", "detail": where}
    assert value not in r.text


def test_numbers_must_be_strings(reviewer: TestClient, invoice: SimpleNamespace) -> None:
    r = reviewer.patch(
        f"/api/v1/invoices/{invoice.id}", headers={"If-Match": "1"}, json={"fields": {"total": 1}}
    )
    assert r.status_code == 422


def test_correction_keeps_human_source_and_writes_one_row_per_value(
    reviewer: TestClient, seed: Callable[..., SimpleNamespace], app_conn: Connection
) -> None:
    meta = {"total": _meta(), "supplier_name": _meta(1.0, "human")}
    inv = seed(meta=meta, lines=[("A", "1", "50", "50"), ("B", "1", "50", "50")])
    r = reviewer.patch(
        f"/api/v1/invoices/{inv.id}",
        headers={"If-Match": "1"},
        json={
            "fields": {"currency": "usd", "total": "115.0", "customer_name": None},
            "line_items": [
                {
                    "position": 1,
                    "description": "A",
                    "quantity": "1",
                    "unit_price": "50",
                    "amount": "50.00",
                },
                {
                    "position": 2,
                    "description": "B",
                    "quantity": "1",
                    "unit_price": "50",
                    "amount": "50",
                },
            ],
        },
    )
    body = r.json()
    assert r.status_code == 200, body
    assert body["currency"] == "USD" and body["customer_name"] is None and body["total"] == "115.00"
    # unchanged total (115.0 == 115.00) and unchanged lines: no correction, no source flip
    assert body["field_meta"]["total"]["source"] == "model"
    assert body["field_meta"]["supplier_name"]["source"] == "human"
    assert body["field_meta"]["currency"]["source"] == "human"
    assert body["field_meta"]["customer_name"] == {
        **body["field_meta"]["customer_name"],
        "source": "human",
        "confidence": 1.0,
    }
    paths = {
        (c["field_path"], c["old_value"], c["new_value"])
        for c in reviewer.get(f"/api/v1/invoices/{inv.id}/history").json()["corrections"]
    }
    assert paths == {("currency", "EUR", "USD"), ("customer_name", "Initech", None)}

    r = reviewer.patch(
        f"/api/v1/invoices/{inv.id}",
        headers={"If-Match": "2"},
        json={
            "line_items": [
                {
                    "position": 1,
                    "description": "A",
                    "quantity": "1",
                    "unit_price": "50",
                    "amount": "50",
                },
                {
                    "position": 2,
                    "description": "B",
                    "quantity": "1",
                    "unit_price": "50",
                    "amount": "49",
                },
            ]
        },
    )
    body = r.json()
    assert r.status_code == 200 and body["version"] == 3
    assert [ln["amount"] for ln in body["line_items"]] == ["50.00", "49.00"]
    assert body["line_items"][1]["meta"]["source"] == "human"
    assert body["line_items"][1]["meta"]["confidence"] == 1.0
    assert body["line_items"][0]["meta"].get("source") != "human"
    assert {"line_amount_mismatch", "lines_sum_mismatch"} <= set(codes(body))
    newest = reviewer.get(f"/api/v1/invoices/{inv.id}/history").json()["corrections"][0]
    assert (newest["field_path"], newest["old_value"], newest["new_value"]) == (
        "line_items[2].amount",
        "50.00",
        "49.00",
    )
    assert newest["user_email"].startswith("t21-")


def test_echoed_values_are_not_reparsed(
    reviewer: TestClient, seed: Callable[..., SimpleNamespace]
) -> None:
    """The UI sends the whole line list back; extracted text the input rules would refuse
    (newline, padding) passes through unchanged and makes no correction."""
    odd = "Line one\nline two "
    inv = seed(lines=[(odd, "1", "50", "50"), ("B", "1", "50", "50")], supplier_name=" Acme Corp")
    detail = reviewer.get(f"/api/v1/invoices/{inv.id}").json()
    lines = detail["line_items"]
    lines[1]["amount"] = "49"
    r = reviewer.patch(
        f"/api/v1/invoices/{inv.id}",
        headers={"If-Match": "1"},
        json={"fields": {"supplier_name": " Acme Corp"}, "line_items": lines},
    )
    assert r.status_code == 200, r.text
    assert r.json()["line_items"][0]["description"] == odd
    hist = reviewer.get(f"/api/v1/invoices/{inv.id}/history").json()["corrections"]
    assert [c["field_path"] for c in hist] == ["line_items[2].amount"]


def test_cas_loses_to_a_write_after_the_read(
    reviewer: TestClient,
    invoice: SimpleNamespace,
    app_conn: Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A writer that commits between PATCH's read and its UPDATE: zero rows -> 409, nothing
    written."""

    async def racing(s: AsyncSession, sn: str | None, nn: str | None) -> None:
        app_conn.execute(
            text("UPDATE invoices SET version = version + 1 WHERE id = :i"), {"i": invoice.id}
        )
        await lock_duplicate_key(s, sn, nn)

    monkeypatch.setattr("docintel.api.invoices.lock_duplicate_key", racing)
    r = reviewer.patch(
        f"/api/v1/invoices/{invoice.id}", headers={"If-Match": "1"}, json={"fields": {"tax": "1"}}
    )
    assert (r.status_code, r.json()) == (409, {"code": "version_conflict"})
    n = app_conn.execute(
        text("SELECT count(*) FROM corrections WHERE invoice_id = :i"), {"i": invoice.id}
    ).scalar_one()
    tax = app_conn.execute(
        text("SELECT tax FROM invoices WHERE id = :i"), {"i": invoice.id}
    ).scalar_one()
    assert n == 0 and tax == Decimal("15.00")


def _approve(c: TestClient, inv: SimpleNamespace, version: int) -> Any:
    return c.post(f"/api/v1/invoices/{inv.id}/approve", headers={"If-Match": str(version)})


def test_correcting_into_a_newer_key_flags_the_newer_invoice(
    reviewer: TestClient, seed: Callable[..., SimpleNamespace]
) -> None:
    """R47: A (older id) corrected to B's number; B is now the duplicate, and its version moved
    so an approve loaded before the correction 409s."""
    a = seed(invoice_number="KEY-A-1", supplier_name="Swap Supplies Ltd")
    b = seed(invoice_number="KEY-B-2", supplier_name="Swap Supplies Ltd")
    r = reviewer.patch(
        f"/api/v1/invoices/{a.id}",
        headers={"If-Match": "1"},
        json={"fields": {"invoice_number": "KEY-B-2"}},
    )
    assert r.status_code == 200 and "duplicate_invoice" not in codes(r.json())  # A is original
    body = reviewer.get(f"/api/v1/invoices/{b.id}").json()
    [dup] = [i for i in body["issues"] if i["code"] == "duplicate_invoice"]
    assert dup["details"] == {"original_invoice_id": str(a.id)}
    assert body["version"] == 2 and body["needs_review"] is True
    assert _approve(reviewer, b, 1).json() == {"code": "version_conflict"}
    assert _approve(reviewer, b, 2).json() == {"code": "open_errors"}


@pytest.mark.parametrize(
    ("status", "after"),
    [("auto_approved", "needs_review"), ("approved", "approved"), ("rejected", "rejected")],
)
def test_counterpart_made_duplicate_review_status(
    reviewer: TestClient, seed: Callable[..., SimpleNamespace], status: str, after: str
) -> None:
    """R47 addendum: auto_approved goes back to review; a human decision is kept, with the
    open duplicate issue and needs_review = true."""
    a = seed(invoice_number="RS-1", supplier_name="Status Supplies Ltd")
    b = seed(invoice_number="RS-2", supplier_name="Status Supplies Ltd", review_status=status)
    r = reviewer.patch(
        f"/api/v1/invoices/{a.id}",
        headers={"If-Match": "1"},
        json={"fields": {"invoice_number": "RS-2"}},
    )
    assert r.status_code == 200
    body = reviewer.get(f"/api/v1/invoices/{b.id}").json()
    assert body["review_status"] == after and body["needs_review"] is True
    assert "duplicate_invoice" in codes(body)


def test_correcting_the_original_away_clears_the_stale_duplicate(
    reviewer: TestClient, seed: Callable[..., SimpleNamespace]
) -> None:
    a = seed(invoice_number="SAME-9", supplier_name="Stale Supplies Ltd")
    b = seed(
        invoice_number="SAME-9",
        supplier_name="Stale Supplies Ltd",
        issues=[("duplicate_invoice", "error", "invoice_number")],
    )
    assert _approve(reviewer, b, 1).json() == {"code": "open_errors"}
    r = reviewer.patch(
        f"/api/v1/invoices/{a.id}",
        headers={"If-Match": "1"},
        json={"fields": {"invoice_number": "SAME-10"}},
    )
    assert r.status_code == 200
    body = reviewer.get(f"/api/v1/invoices/{b.id}").json()
    assert "duplicate_invoice" not in codes(body) and body["needs_review"] is False
    r = _approve(reviewer, b, 2)
    assert r.status_code == 200 and r.json()["review_status"] == "approved"


def test_line_additions_and_removals_are_recorded(
    reviewer: TestClient,
    seed: Callable[..., SimpleNamespace],
    app_conn: Connection,
    embedder: FakeEmbedder,
) -> None:
    inv = seed(
        review_status="approved",
        lines=[("A", "1", "50", "50"), (None, None, None, None), ("C", None, None, "5")],
    )
    url = f"/api/v1/invoices/{inv.id}"
    keep = {"position": 1, "description": "A", "quantity": "1", "unit_price": "50", "amount": "50"}
    empty = {"position": 7, "description": None, "quantity": None}
    r = reviewer.patch(url, headers={"If-Match": "1"}, json={"line_items": [keep, empty]})
    assert (r.status_code, r.json()) == (422, {"code": "invalid_value", "detail": "line_items"})

    calls = embedder.calls
    r = reviewer.patch(url, headers={"If-Match": "1"}, json={"line_items": [keep]})
    body = r.json()
    assert r.status_code == 200 and [ln["position"] for ln in body["line_items"]] == [1]
    assert body["review_status"] == "needs_review" and embedder.calls > calls
    hist = {
        (c["field_path"], c["old_value"], c["new_value"])
        for c in reviewer.get(f"{url}/history").json()["corrections"]
    }
    assert hist == {
        ("line_items[2]", "row", None),
        ("line_items[3].description", "C", None),
        ("line_items[3].amount", "5.00", None),
    }
    n = app_conn.execute(
        text("SELECT count(*) FROM audit_log WHERE action = 'invoice.correct' AND object_id = :i"),
        {"i": inv.id},
    ).scalar_one()
    assert n == 1


def test_line_issues_use_the_stored_position(
    reviewer: TestClient, invoice: SimpleNamespace
) -> None:
    lines = [
        {"position": 5, "description": "x", "quantity": "1", "unit_price": "50", "amount": "50"},
        {"position": 9, "description": "y", "quantity": "2", "unit_price": "25", "amount": "40"},
    ]
    r = reviewer.patch(
        f"/api/v1/invoices/{invoice.id}", headers={"If-Match": "1"}, json={"line_items": lines}
    )
    [issue] = [i for i in r.json()["issues"] if i["code"] == "line_amount_mismatch"]
    assert issue["details"]["position"] == 9 and issue["message"].startswith("line 9:")
    assert issue["field"] == "line_items[9].amount"


def test_views_are_audited_once_per_window(
    viewer: TestClient, invoice: SimpleNamespace, app_conn: Connection
) -> None:
    for _ in range(3):
        assert viewer.get(f"/api/v1/invoices/{invoice.id}").status_code == 200
    n = app_conn.execute(
        text(
            "SELECT count(*) FROM audit_log WHERE action = 'invoice.view' AND object_id = :i "
            "AND user_id = :u"
        ),
        {"i": invoice.id, "u": viewer.user_id},  # type: ignore[attr-defined]
    ).scalar_one()
    assert n == 1


def test_correction_re_routes_review_and_keeps_pipeline_flags(
    reviewer: TestClient, seed: Callable[..., SimpleNamespace]
) -> None:
    inv = seed(
        review_status="auto_approved",
        issues=[("suspicious_content", "warning", None), ("uncertain_split", "warning", None)],
    )
    r = reviewer.patch(
        f"/api/v1/invoices/{inv.id}", headers={"If-Match": "1"}, json={"fields": {"tax": "15.01"}}
    )
    body = r.json()
    assert {"suspicious_content", "uncertain_split"} <= set(codes(body))
    assert body["review_status"] == "needs_review" and body["needs_review"] is True


def test_correction_finds_duplicates(
    reviewer: TestClient, seed: Callable[..., SimpleNamespace]
) -> None:
    first = seed(invoice_number="DUP-77", supplier_name="Dupe Supplies Ltd")
    second = seed(invoice_number="OTHER-1", supplier_name="Dupe Supplies Ltd")
    r = reviewer.patch(
        f"/api/v1/invoices/{second.id}",
        headers={"If-Match": "1"},
        json={"fields": {"invoice_number": "dup 77"}},
    )
    body = r.json()
    dup = [i for i in body["issues"] if i["code"] == "duplicate_invoice"]
    assert dup and dup[0]["details"] == {"original_invoice_id": str(first.id)}
    assert body["issue_counts"]["error"] >= 1


def test_concurrent_corrections_one_wins(reviewer: TestClient, invoice: SimpleNamespace) -> None:
    url = f"/api/v1/invoices/{invoice.id}"
    a = reviewer.patch(url, headers={"If-Match": '"1"'}, json={"fields": {"tax": "15.00"}})
    b = reviewer.patch(url, headers={"If-Match": "1"}, json={"fields": {"tax": "14.00"}})
    assert (a.status_code, b.status_code) == (200, 409)
    assert reviewer.patch(url, headers={"If-Match": "abc"}, json={}).status_code == 428


def test_correction_survives_embed_outage(
    reviewer: TestClient, invoice: SimpleNamespace, embedder: FakeEmbedder
) -> None:
    embedder.down = True
    r = reviewer.patch(
        f"/api/v1/invoices/{invoice.id}",
        headers={"If-Match": "1"},
        json={"fields": {"supplier_name": "Acme Corporation"}},
    )
    assert r.status_code == 200 and r.json()["supplier_name"] == "Acme Corporation"
    assert embedder.calls >= 1


# --- approve / reject -----------------------------------------------------------------------


def test_approve_and_reject(
    reviewer: TestClient,
    viewer: TestClient,
    seed: Callable[..., SimpleNamespace],
    app_conn: Connection,
) -> None:
    v1 = {"If-Match": "1"}
    warn = seed(issues=[("low_confidence", "warning", "total")])
    assert viewer.post(f"/api/v1/invoices/{warn.id}/approve", headers=v1).status_code == 403
    r = reviewer.post(f"/api/v1/invoices/{warn.id}/approve")
    assert (r.status_code, r.json()) == (428, {"code": "precondition_required"})
    r = reviewer.post(f"/api/v1/invoices/{warn.id}/approve", headers=v1)
    assert r.status_code == 200 and r.json()["review_status"] == "approved"
    assert r.json()["version"] == 2
    r = reviewer.post(f"/api/v1/invoices/{warn.id}/reject", headers=v1)  # stale
    assert (r.status_code, r.json()) == (409, {"code": "version_conflict"})
    err = seed(issues=[("missing_field", "error", "currency")])
    r = reviewer.post(f"/api/v1/invoices/{err.id}/reject", headers=v1)
    assert r.status_code == 200 and r.json()["review_status"] == "rejected"
    n = app_conn.execute(
        text(
            "SELECT count(*) FROM audit_log WHERE action IN ('invoice.approve', 'invoice.reject') "
            "AND object_id IN (:a, :b)"
        ),
        {"a": warn.id, "b": err.id},
    ).scalar_one()
    assert n == 2
    assert reviewer.post(f"/api/v1/invoices/{uuid4()}/approve", headers=v1).status_code == 404


# --- history --------------------------------------------------------------------------------


def test_history_lists_runs_newest_first(
    viewer: TestClient, invoice: SimpleNamespace, app_conn: Connection
) -> None:
    for model, usage in (
        ("m-old", {"input_tokens": 10, "output_tokens": 5, "cost_usd": None, "latency_ms": 9}),
        ("m-new", {"input_tokens": 20, "output_tokens": 7, "cost_usd": "0.0140", "latency_ms": 12}),
    ):
        app_conn.execute(
            text(
                "INSERT INTO extraction_runs (document_id, provider, model, prompt_version, "
                "schema_version, usage, status, created_at) VALUES (:d, 'claude', :m, 'abc', 1, "
                "CAST(:u AS jsonb), 'succeeded', clock_timestamp())"
            ),
            {"d": invoice.document_id, "m": model, "u": json.dumps(usage)},
        )
    body = viewer.get(f"/api/v1/invoices/{invoice.id}/history").json()
    assert body["corrections"] == []
    assert [r["model"] for r in body["runs"]] == ["m-new", "m-old"]
    assert {(r["schema_version"], r["prompt_version"]) for r in body["runs"]} == {(1, "abc")}
    assert body["runs"][0]["usage"] == {
        "input_tokens": 20,
        "output_tokens": 7,
        "cost_usd": "0.014",  # money.to_wire
        "latency_ms": 12,
    }
    assert body["runs"][1]["usage"]["cost_usd"] is None
    assert viewer.get(f"/api/v1/invoices/{uuid4()}/history").status_code == 404


# --- stats ----------------------------------------------------------------------------------


def test_stats_sql(alembic_engine: Engine, migrated: None) -> None:
    """On an emptied database inside a rolled-back owner transaction, so the numbers are exact."""
    url = alembic_engine.url.render_as_string(hide_password=False)

    async def go() -> dict[str, Any]:
        engine = create_async_engine(url)
        try:
            async with AsyncSession(engine) as s, s.begin():
                ex = s.execute
                await ex(text("DELETE FROM files"))
                await ex(text("DELETE FROM corrections"))
                fid = (
                    await ex(
                        text(
                            "INSERT INTO files (sha256, original_name, size_bytes, blob_prefix) "
                            "VALUES ('s', 'x', 1, 'p') RETURNING id"
                        )
                    )
                ).scalar_one()
                docs = []
                for status in ("completed", "completed", "completed", "completed", "failed"):
                    docs.append(
                        (
                            await ex(
                                text(
                                    "INSERT INTO documents (file_id, page_from, page_to, status, "
                                    "error_code) VALUES (:f, 1, 1, :s, :e) RETURNING id"
                                ),
                                {
                                    "f": fid,
                                    "s": status,
                                    "e": "llm_refused" if status == "failed" else None,
                                },
                            )
                        ).scalar_one()
                    )
                # failures_by_code: a rejected live file counts, an erased one does not
                await ex(
                    text(
                        "INSERT INTO files (sha256, original_name, size_bytes, blob_prefix, "
                        "status, error_code, deleted_at) VALUES "
                        "('r', 'x', 1, 'p', 'rejected', 'encrypted', NULL), "
                        "('d', '', 1, 'p', 'rejected', 'corrupt', now())"
                    )
                )
                # confirmations (old == new) and decision reasons are not corrections
                await ex(
                    text(
                        "INSERT INTO corrections (invoice_id, field_path, old_value, new_value) "
                        "VALUES (:i, 'total', '\"1\"', '\"1\"'), (:i, 'review_reason', NULL, "
                        "'\"dup\"')"
                    ),
                    {"i": uuid4()},
                )
                for d, rs in zip(
                    docs,
                    ("auto_approved", "needs_review", "approved", "auto_approved"),
                    strict=False,
                ):
                    await ex(
                        text("INSERT INTO invoices (document_id, review_status) VALUES (:d, :r)"),
                        {"d": d, "r": rs},
                    )
                for path in ("total", "total", "line_items[1].amount", "line_items[3].amount"):
                    await ex(
                        text(
                            "INSERT INTO corrections (invoice_id, field_path, old_value, "
                            "new_value) VALUES (:i, :p, '\"1\"', '\"2\"')"
                        ),
                        {"i": uuid4(), "p": path},
                    )
                for ms in (100, 200, 300, 400):
                    await ex(
                        text(
                            "INSERT INTO stage_runs (file_id, run_no, stage, status, duration_ms) "
                            "VALUES (:f, 1, 'extract', 'succeeded', :ms)"
                        ),
                        {"f": fid, "ms": ms},
                    )
                await ex(
                    text(
                        "INSERT INTO stage_runs (file_id, run_no, stage, status, duration_ms) "
                        "VALUES (:f, 1, 'extract', 'failed', 99999)"
                    ),
                    {"f": fid},
                )
                for d, cost in ((docs[0], "0.010"), (docs[0], "0.002"), (docs[1], None)):
                    await ex(
                        text(
                            "INSERT INTO extraction_runs (document_id, provider, model, "
                            "prompt_version, schema_version, usage, status) VALUES (:d, 'claude', "
                            "'m', 'p', 1, CAST(:u AS jsonb), 'succeeded')"
                        ),
                        {"d": d, "u": json.dumps({"cost_usd": cost})},
                    )
                out = await compute_stats(s)
                await s.rollback()
                return out
        finally:
            await engine.dispose()

    out = asyncio.run(go())
    assert out == {
        "straight_through_rate": 0.5,
        "review_rate": 0.5,
        "corrections_by_field": {"total": 2, "line_items.amount": 2},
        "stage_latency_ms": {"extract": {"p50": 250.0, "p95": 385.0}},
        "cost_usd_per_document": "0.012",  # costed documents only; money.to_wire
        "documents_by_status": {"completed": 4, "failed": 1},
        "invoices_total": 4,
        "review_backlog": {
            "count": 1,
            "oldest_created_at": out["review_backlog"]["oldest_created_at"],
        },
        "failures_by_code": {"llm_refused": 1, "encrypted": 1},
        "cost_usd_total": "0.012",
    }
    assert out["review_backlog"]["oldest_created_at"] is not None


def test_stats_route(viewer: TestClient, anonymous: TestClient) -> None:
    body = viewer.get("/api/v1/stats").json()
    assert set(body) == {
        "straight_through_rate",
        "review_rate",
        "corrections_by_field",
        "stage_latency_ms",
        "cost_usd_per_document",
        "documents_by_status",
        "invoices_total",
        "review_backlog",
        "failures_by_code",
        "cost_usd_total",
    }
    assert anonymous.get("/api/v1/stats").status_code == 401


# --- metrics --------------------------------------------------------------------------------


def test_metrics_is_internal_and_admin_only(
    admin: TestClient,
    viewer: TestClient,
    anonymous: TestClient,
    seed: Callable[..., SimpleNamespace],
    app_conn: Connection,
) -> None:
    # Seeds every series it asserts, so it passes on a fresh database.
    invoice = seed(issues=[("low_confidence", "warning", "total")])  # also 2 pages
    app_conn.execute(
        text(
            "INSERT INTO corrections (invoice_id, field_path, new_value) "
            "VALUES (:i, 'line_items[4].amount', '\"2\"')"
        ),
        {"i": invoice.id},
    )
    app_conn.execute(
        text(
            "INSERT INTO stage_runs (file_id, run_no, stage, status, duration_ms) "
            "VALUES (:f, 1, 'extract', 'succeeded', 1500)"
        ),
        {"f": invoice.file_id},
    )
    usage = {"input_tokens": 100, "output_tokens": 20, "cost_usd": "0.0100", "latency_ms": 5}
    app_conn.execute(
        text(
            "INSERT INTO extraction_runs (document_id, provider, model, prompt_version, "
            "schema_version, usage, status) VALUES (:d, 'claude', 'm', 'p', 1, CAST(:u AS jsonb), "
            "'succeeded')"
        ),
        {"d": invoice.document_id, "u": json.dumps(usage)},
    )
    assert anonymous.get("/metrics").status_code == 401
    assert viewer.get("/metrics").status_code == 403
    assert admin.get("/api/v1/metrics").status_code == 404  # root path only (ruling R4)
    r = admin.get("/metrics")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    for series in (
        "docintel_stage_duration_seconds_bucket",
        "docintel_files{",
        "docintel_documents{",
        "docintel_invoices{",
        "docintel_llm_tokens",
        "docintel_llm_cost_usd",
        "docintel_pages",
        "docintel_validation_issues{",
        "docintel_corrections",
    ):
        assert series in r.text, series
    assert 'docintel_documents{status="completed"}' in r.text
    assert 'docintel_validation_issues{code="low_confidence",severity="warning"}' in r.text
    assert 'docintel_corrections{field="line_items.amount"}' in r.text
    assert 'docintel_pages{engine="",source="text_layer"}' in r.text
    assert 'docintel_stage_duration_seconds_bucket{le="2.5",stage="extract"}' in r.text
    assert 'docintel_llm_tokens{direction="input",model="m",provider="claude"}' in r.text


# --- Task 21b: erasure, page images, reconciliation, config, retention ----------------------

PNG = b"\x89PNG\r\n\x1a\n" + b"page-image-bytes"


async def _one(data: bytes) -> AsyncIterator[bytes]:
    yield data


def blob_count(prefix: str) -> int:
    async def go() -> int:
        async with blob._client() as s3:  # pyright: ignore[reportPrivateUsage]
            r = await s3.list_objects_v2(Bucket=get_settings().S3_BUCKET, Prefix=prefix + "/")
            return int(r.get("KeyCount", 0))

    return asyncio.run(go())


def count(conn: Connection, table: str, **where: Any) -> int:
    cond = " AND ".join(f"{k} = :{k}" for k in where)
    return int(conn.execute(text(f"SELECT count(*) FROM {table} WHERE {cond}"), where).scalar_one())  # noqa: S608


@pytest.fixture
def with_blobs(
    app: FastAPI, app_conn: Connection
) -> Iterator[Callable[[SimpleNamespace], SimpleNamespace]]:
    """Give a seeded invoice's file real encrypted blobs: the original and two page PNGs."""
    prefixes: list[str] = []

    def make(inv: SimpleNamespace) -> SimpleNamespace:
        prefix, dek = f"files/{uuid4().hex}", blob.new_dek()
        prefixes.append(prefix)

        async def put() -> None:
            for key in ("original", "pages/1.png", "pages/2.png"):
                await blob.put_stream(f"{prefix}/{key}", _one(PNG), dek, 1 << 20)

        asyncio.run(put())
        app_conn.execute(
            text("UPDATE files SET blob_prefix = :p, wrapped_dek = :w WHERE id = :f"),
            {"p": prefix, "w": blob.wrap(dek, prefix.encode()), "f": inv.file_id},
        )
        app_conn.execute(
            text(
                "UPDATE pages SET image_key = :p || '/pages/' || page_no || '.png' "
                "WHERE file_id = :f"
            ),
            {"p": prefix, "f": inv.file_id},
        )
        return SimpleNamespace(
            id=inv.file_id,
            invoice_id=inv.id,
            document_id=inv.document_id,
            invoice_number=inv.invoice_number,
            blob_prefix=prefix,
        )

    yield make
    for p in prefixes:
        asyncio.run(blob.delete_prefix(p + "/"))


@pytest.fixture
def processed_file(
    seed: Callable[..., SimpleNamespace], with_blobs: Callable[[SimpleNamespace], SimpleNamespace]
) -> SimpleNamespace:
    return with_blobs(seed(lines=[("Widget", "1", "100.00", "100.00")]))


def test_erasure_removes_everything_derived(
    admin: TestClient,
    reviewer: TestClient,
    viewer: TestClient,
    processed_file: SimpleNamespace,
    seed: Callable[..., SimpleNamespace],
    app_conn: Connection,
) -> None:
    f = processed_file
    fid, iid = f.id, f.invoice_id
    r = reviewer.patch(
        f"/api/v1/invoices/{iid}", headers={"If-Match": "1"}, json={"fields": {"tax": "16.00"}}
    )
    assert r.status_code == 200 and count(app_conn, "corrections", invoice_id=iid) == 1
    other = seed()
    rec = app_conn.execute(
        text(
            "INSERT INTO reconciliations (left_file_id, right_file_id) VALUES (:l, :r) RETURNING id"
        ),
        {"l": other.file_id, "r": fid},
    ).scalar_one()
    app_conn.execute(
        text(
            "INSERT INTO stage_runs (file_id, run_no, stage, status, metrics) VALUES "
            "(:f, 1, 'inspect', 'succeeded', '{\"sheets_meta\": [{\"name\": \"Payroll\"}]}')"
        ),
        {"f": fid},
    )

    assert viewer.delete(f"/api/v1/files/{fid}").status_code == 403
    assert reviewer.delete(f"/api/v1/files/{fid}").status_code == 403
    assert admin.delete(f"/api/v1/files/{fid}").status_code == 204

    # the brief's checks
    for table in ("pages", "documents"):
        assert count(app_conn, table, file_id=fid) == 0
    assert count(app_conn, "invoices", id=iid) == 0
    assert blob_count(f.blob_prefix) == 0
    row = app_conn.execute(
        text("SELECT wrapped_dek, original_name, sha256, deleted_at FROM files WHERE id = :f"),
        {"f": fid},
    ).one()
    assert row.wrapped_dek is None and row.original_name == "" and row.deleted_at is not None
    assert row.sha256 is None  # the hash would show a known file was once uploaded
    # keyword: the fake embedder gives every invoice the same vector, so a semantic leg would
    # return unrelated leftovers; hybrid must not return the erased invoice either
    q = {"q": f.invoice_number}
    assert admin.get("/api/v1/search", params=q | {"mode": "keyword"}).json()["total"] == 0
    assert str(iid) not in [x["id"] for x in admin.get("/api/v1/search", params=q).json()["items"]]
    assert count(app_conn, "audit_log", action="file.delete", object_id=fid) == 1
    # corrections, line items, reconciliations, stage metrics: gone too
    assert count(app_conn, "corrections", invoice_id=iid) == 0
    assert count(app_conn, "line_items", invoice_id=iid) == 0
    assert count(app_conn, "reconciliations", id=rec) == 0
    metrics = app_conn.execute(
        text("SELECT metrics FROM stage_runs WHERE file_id = :f"), {"f": fid}
    ).scalars()
    assert list(metrics) == [None]
    audit = app_conn.execute(
        text(
            "SELECT user_id, object_type FROM audit_log "
            "WHERE action = 'file.delete' AND object_id = :f"
        ),
        {"f": fid},
    ).one()
    assert audit.user_id == admin.user_id and audit.object_type == "file"  # type: ignore[attr-defined]
    # nothing about the file is readable through the API
    for path in (
        f"/api/v1/files/{fid}",
        f"/api/v1/invoices/{iid}",
        f"/api/v1/invoices/{iid}/history",
        f"/api/v1/files/{fid}/pages/1/image",
        f"/api/v1/reconciliations/{rec}",
    ):
        assert admin.get(path).status_code == 404, path
    assert admin.get("/api/v1/invoices", params={"file_id": str(fid)}).json()["total"] == 0
    listed = admin.get("/api/v1/files", params={"limit": 100}).json()["items"]
    assert str(fid) not in [x["id"] for x in listed]
    assert str(rec) not in [x["id"] for x in admin.get("/api/v1/reconciliations").json()["items"]]
    assert admin.delete(f"/api/v1/files/{fid}").status_code == 404  # already erased


def test_erasure_refused_while_processing(
    admin: TestClient, invoice: SimpleNamespace, app_conn: Connection
) -> None:
    app_conn.execute(
        text("UPDATE files SET status = 'processing' WHERE id = :f"), {"f": invoice.file_id}
    )
    r = admin.delete(f"/api/v1/files/{invoice.file_id}")
    assert r.status_code == 409 and r.json() == {"code": "busy"}
    assert count(app_conn, "invoices", id=invoice.id) == 1
    assert admin.delete(f"/api/v1/files/{uuid4()}").status_code == 404


def test_erasure_clears_counterpart_duplicates(
    admin: TestClient, seed: Callable[..., SimpleNamespace], viewer: TestClient
) -> None:
    number = f"DUP-{uuid4().hex[:8]}"
    first = seed(invoice_number=number)
    copy_ = seed(invoice_number=number, issues=[("duplicate_invoice", "warning", "invoice_number")])
    assert "duplicate_invoice" in codes(viewer.get(f"/api/v1/invoices/{copy_.id}").json())
    assert admin.delete(f"/api/v1/files/{first.file_id}").status_code == 204
    after = viewer.get(f"/api/v1/invoices/{copy_.id}").json()
    assert "duplicate_invoice" not in codes(after) and after["version"] == 2


def test_page_image_is_private(
    viewer: TestClient, anonymous: TestClient, processed_file: SimpleNamespace
) -> None:
    fid = processed_file.id
    r = viewer.get(f"/api/v1/files/{fid}/pages/1/image")
    assert (
        r.headers["content-type"] == "image/png"
        and r.headers["cache-control"] == "private, no-store"
    )
    assert r.content == PNG
    assert anonymous.get(f"/api/v1/files/{fid}/pages/1/image").status_code == 401
    assert viewer.get(f"/api/v1/files/{fid}/pages/9/image").status_code == 404
    asyncio.run(blob.delete_prefix(f"{processed_file.blob_prefix}/pages/2.png"))
    assert viewer.get(f"/api/v1/files/{fid}/pages/2/image").status_code == 404  # blob gone


def test_reconciliation_snapshot(
    reviewer: TestClient,
    viewer: TestClient,
    seed: Callable[..., SimpleNamespace],
    app_conn: Connection,
) -> None:
    n = f"R-{uuid4().hex[:8]}"
    left = seed(invoice_number=n, lines=[("a", "1", "115.00", "115.00")])
    right = seed(invoice_number=n, total=Decimal("115.1234"), lines=[("a", "1", "115", "115")])
    lone = seed(supplier_name="Zed Unrelated", total=Decimal("9.99"))
    app_conn.execute(
        text("UPDATE files SET status = 'completed_with_errors' WHERE id = :f"),
        {"f": right.file_id},
    )
    body = {"left_file_id": str(left.file_id), "right_file_id": str(right.file_id)}
    assert viewer.post("/api/v1/reconciliations", json=body).status_code == 403
    r = reviewer.post("/api/v1/reconciliations", json=body)
    assert r.status_code == 201, r.text
    snap = r.json()
    assert snap["summary"] == {"match": 0, "mismatch": 1, "missing_left": 0, "missing_right": 0}
    [item] = snap["items"]
    assert (item["left_id"], item["right_id"]) == (str(left.id), str(right.id))
    assert item["outcome"] == "mismatch" and item["diffs"] == {"total": ["115.00", "115.1234"]}
    assert item["notes"] == []
    got = viewer.get(f"/api/v1/reconciliations/{snap['id']}").json()
    assert got == snap and set(got) == {
        "id",
        "left_file_id",
        "right_file_id",
        "created_at",
        "summary",
        "items",
    }

    r2 = reviewer.post(
        "/api/v1/reconciliations",
        json={"left_file_id": str(left.file_id), "right_file_id": str(lone.file_id)},
    ).json()
    assert r2["summary"] == {"match": 0, "mismatch": 0, "missing_left": 1, "missing_right": 1}
    # reconcile()'s order: left invoices, then unpaired right ones
    assert [i["outcome"] for i in r2["items"]] == ["missing_right", "missing_left"]
    listed = viewer.get("/api/v1/reconciliations").json()
    ids = [x["id"] for x in listed["items"]]
    assert ids.index(r2["id"]) < ids.index(snap["id"])  # newest first
    assert listed["items"][ids.index(r2["id"])]["summary"] == r2["summary"]
    assert viewer.get(f"/api/v1/reconciliations/{uuid4()}").status_code == 404


def test_reconciliation_needs_finished_files(
    reviewer: TestClient, seed: Callable[..., SimpleNamespace], app_conn: Connection
) -> None:
    a, b = seed(), seed()
    body = {"left_file_id": str(a.file_id), "right_file_id": str(b.file_id)}
    for status in ("uploaded", "processing", "failed", "rejected"):
        app_conn.execute(
            text("UPDATE files SET status = :s WHERE id = :f"), {"s": status, "f": b.file_id}
        )
        r = reviewer.post("/api/v1/reconciliations", json=body)
        assert r.status_code == 409 and r.json() == {"code": "not_completed"}, status
    missing = {"left_file_id": str(a.file_id), "right_file_id": str(uuid4())}
    assert reviewer.post("/api/v1/reconciliations", json=missing).status_code == 404


def test_config_route(admin: TestClient, viewer: TestClient, app_conn: Connection) -> None:
    # a worker another suite ran (tests/failure) may have published its settings: start clean
    app_conn.execute(text("DELETE FROM worker_settings"))
    assert viewer.get("/api/v1/config").status_code == 403
    cfg = admin.get("/api/v1/config").json()
    assert set(cfg) == {
        "provider",
        "models",
        "prompt_versions",
        "extract_send_images",
        "second_reader",
        "grounding_mode",
        "ocr_engine",
        "review_threshold",
        "calibration_fitted",
        "llm_concurrency",
        "private_mode",
        "build_id",
        "worker_settings_updated_at",
    }
    assert len(cfg["build_id"]) >= 12 and cfg["worker_settings_updated_at"] is None
    assert cfg["review_threshold"] == 0.85 and cfg["grounding_mode"] == "on"
    assert cfg["provider"] in ("claude", "local") and isinstance(cfg["private_mode"], bool)
    assert set(cfg["models"]) == {"segment", "extract", "verify", "map", "query"}
    assert all(len(v) == 12 for v in cfg["prompt_versions"].values())
    assert isinstance(cfg["calibration_fitted"], bool) and isinstance(cfg["llm_concurrency"], int)


def test_file_lookup(
    admin: TestClient,
    viewer: TestClient,
    seed: Callable[..., SimpleNamespace],
    app_conn: Connection,
) -> None:
    inv = seed()
    h = app_conn.execute(
        text("SELECT sha256 FROM files WHERE id = :f"), {"f": inv.file_id}
    ).scalar_one()
    assert viewer.get("/api/v1/files/lookup", params={"sha256": h}).status_code == 403
    r = admin.get("/api/v1/files/lookup", params={"sha256": h.upper()}).json()
    assert r == {
        "exists": True,
        "file_id": str(inv.file_id),
        "status": "completed",
        "owner_is_caller": False,  # seeded with no uploader
    }
    for bad in ("zz", "ab" * 31, "ab" * 33, ""):
        assert admin.get("/api/v1/files/lookup", params={"sha256": bad}).status_code == 422
    assert admin.get("/api/v1/files/lookup").status_code == 422
    miss = admin.get("/api/v1/files/lookup", params={"sha256": "0" * 64}).json()
    assert miss == {"exists": False, "file_id": None, "status": None, "owner_is_caller": False}
    app_conn.execute(
        text(
            "UPDATE files SET uploaded_by = (SELECT id FROM users WHERE role = 'admin' "
            "ORDER BY created_at DESC LIMIT 1) WHERE id = :f"
        ),
        {"f": inv.file_id},
    )
    assert admin.get("/api/v1/files/lookup", params={"sha256": h}).json()["owner_is_caller"]
    assert admin.delete(f"/api/v1/files/{inv.file_id}").status_code == 204
    gone = admin.get("/api/v1/files/lookup", params={"sha256": h}).json()
    assert gone["exists"] is False and gone["file_id"] is None


def test_file_lookup_rate_limited(admin: TestClient, app_conn: Connection) -> None:
    app_conn.execute(text("DELETE FROM rate_counters WHERE key LIKE 'lookup:%'"))
    codes = [
        admin.get("/api/v1/files/lookup", params={"sha256": "1" * 64}).status_code
        for _ in range(61)
    ]
    assert codes[:60] == [200] * 60 and codes[60] == 429
    app_conn.execute(text("DELETE FROM rate_counters WHERE key LIKE 'lookup:%'"))


def test_retention(
    app: FastAPI,
    seed: Callable[..., SimpleNamespace],
    with_blobs: Callable[[SimpleNamespace], SimpleNamespace],
    make_client: Callable[[str], TestClient],
    app_conn: Connection,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # an erased file whose blob delete failed: the sweep deletes the objects
    gone = with_blobs(seed())
    app_conn.execute(
        text("UPDATE files SET deleted_at = now(), wrapped_dek = NULL WHERE id = :f"),
        {"f": gone.id},
    )
    # a live file past RETENTION_DAYS is erased; a fresh one is kept
    old, fresh = with_blobs(seed()), seed()
    app_conn.execute(
        text("UPDATE files SET created_at = now() - interval '40 days' WHERE id = :f"),
        {"f": old.id},
    )
    uid = make_client("viewer").user_id  # type: ignore[attr-defined]
    for age in ("2 hours", "1 minute"):
        app_conn.execute(
            text(
                "INSERT INTO search_requests (user_id, query, today, created_at) "
                "VALUES (:u, 'q', current_date, now() - CAST(:a AS interval))"
            ),
            {"u": uid, "a": age},
        )
    key = f"t21b-{uuid4().hex}"
    app_conn.execute(
        text(
            "INSERT INTO rate_counters (key, window_start, count) "
            "VALUES (:k, now() - interval '3 days', 1)"
        ),
        {"k": key},
    )
    monkeypatch.setenv("RETENTION_DAYS", "30")
    get_settings.cache_clear()

    cli.main(["retention"])
    assert blob_count(gone.blob_prefix) == 0 and blob_count(old.blob_prefix) == 0
    assert count(app_conn, "invoices", id=old.invoice_id) == 0
    row = app_conn.execute(
        text("SELECT deleted_at, wrapped_dek FROM files WHERE id = :f"), {"f": old.id}
    ).one()
    assert row.deleted_at is not None and row.wrapped_dek is None
    assert count(app_conn, "invoices", id=fresh.id) == 1
    assert count(app_conn, "audit_log", action="file.delete", object_id=old.id) == 1
    assert count(app_conn, "search_requests", user_id=uid) == 1  # only the fresh one
    assert count(app_conn, "rate_counters", key=key) == 0
    cli.main(["retention"])  # idempotent
    assert capsys.readouterr().out.count("retention:") == 2


# --- R53 (contracts §9): review-workflow additions ------------------------------------------


def test_summary_version_issue_code_and_queue_order(
    viewer: TestClient, reviewer: TestClient, seed: Callable[..., SimpleNamespace]
) -> None:
    sup = f"Queue Order {uuid4().hex[:6]}"
    done = seed(supplier_name=sup)  # no issues: needs_review false
    old = seed(supplier_name=sup, issues=[("low_confidence", "warning", "total")])
    new = seed(supplier_name=sup, issues=[("missing_field", "error", "currency")])
    items = viewer.get("/api/v1/invoices", params={"supplier": sup, "sort": "queue"}).json()[
        "items"
    ]
    # review queue: needs_review first, then oldest first
    assert [i["id"] for i in items] == [str(old.id), str(new.id), str(done.id)]
    assert all(i["version"] == 1 for i in items)
    r = viewer.get("/api/v1/invoices", params={"supplier": sup, "issue_code": "missing_field"})
    assert [i["id"] for i in r.json()["items"]] == [str(new.id)] and r.json()["total"] == 1
    # bulk approve straight from the list, with the listed version
    v = next(i["version"] for i in items if i["id"] == str(old.id))
    ok = reviewer.post(f"/api/v1/invoices/{old.id}/approve", headers={"If-Match": str(v)})
    assert ok.status_code == 200 and ok.json()["version"] == v + 1
    # a resolved issue no longer matches
    hit = viewer.get(
        "/api/v1/invoices", params={"supplier": sup, "issue_code": "low_confidence"}
    ).json()
    assert [i["id"] for i in hit["items"]] == [str(old.id)]
    sr = viewer.get("/api/v1/search", params={"supplier": sup, "mode": "keyword"}).json()
    assert {i["version"] for i in sr["items"]} == {1, 2}


def test_line_issue_paths_and_details(
    reviewer: TestClient, seed: Callable[..., SimpleNamespace]
) -> None:
    inv = seed(total=Decimal("115.00"))
    r = reviewer.patch(
        f"/api/v1/invoices/{inv.id}",
        headers={"If-Match": "1"},
        json={
            "line_items": [
                {
                    "position": 5,
                    "description": "x",
                    "quantity": "1",
                    "unit_price": "60",
                    "amount": "60",
                },
                {
                    "position": 9,
                    "description": "y",
                    "quantity": "2",
                    "unit_price": "25",
                    "amount": "40",
                },
            ]
        },
    )
    [issue] = [i for i in r.json()["issues"] if i["code"] == "line_amount_mismatch"]
    assert issue["field"] == "line_items[9].amount"
    assert issue["details"] == {
        "position": 9,
        "quantity": "2.00",
        "unit_price": "25.00",
        "expected": "50.00",
        "actual": "40.00",
    }


def test_confirm_marks_human_and_resolves(
    reviewer: TestClient, seed: Callable[..., SimpleNamespace], app_conn: Connection
) -> None:
    meta = {
        "total": _meta(0.5),
        "supplier_name": _meta(0.95, rejected={"value": "Acne", "reason": "not_found"}),
    }
    inv = seed(meta=meta, issues=[("low_confidence", "warning", "total")])
    body = reviewer.get(f"/api/v1/invoices/{inv.id}").json()
    r = reviewer.patch(
        f"/api/v1/invoices/{inv.id}",
        headers={"If-Match": str(body["version"])},
        json={"confirm": ["total", "supplier_name"]},
    )
    out = r.json()
    assert r.status_code == 200 and out["version"] == 2
    assert out["total"] == "115.00" and out["supplier_name"] == "Acme Corp"
    for f in ("total", "supplier_name"):
        assert (out["field_meta"][f]["source"], out["field_meta"][f]["confidence"]) == (
            "human",
            1.0,
        )
    assert not {"low_confidence", "ungrounded_value"} & set(codes(out))
    hist = reviewer.get(f"/api/v1/invoices/{inv.id}/history").json()["corrections"]
    assert sorted((c["field_path"], c["old_value"], c["new_value"]) for c in hist) == [
        ("supplier_name", "Acme Corp", "Acme Corp"),
        ("total", "115.00", "115.00"),
    ]
    # confirming again is a no-op; a changed field is not also confirmed; bad paths are 422
    r = reviewer.patch(
        f"/api/v1/invoices/{inv.id}",
        headers={"If-Match": "2"},
        json={"confirm": ["total", "tax"], "fields": {"tax": "16.00"}},
    )
    hist = reviewer.get(f"/api/v1/invoices/{inv.id}/history").json()["corrections"]
    assert [(c["field_path"], c["new_value"]) for c in hist if c["field_path"] == "tax"] == [
        ("tax", "16.00")
    ]
    assert len(hist) == 3
    for bad in (["nope"], ["line_items[1].amount"]):
        r = reviewer.patch(
            f"/api/v1/invoices/{inv.id}", headers={"If-Match": "3"}, json={"confirm": bad}
        )
        assert r.status_code == 422 and r.json() == {"code": "invalid_value", "detail": "confirm"}


def test_decisions_and_reasons(
    reviewer: TestClient, seed: Callable[..., SimpleNamespace], app_conn: Connection
) -> None:
    inv = seed()
    url = f"/api/v1/invoices/{inv.id}"
    assert (
        reviewer.patch(url, headers={"If-Match": "1"}, json={"fields": {"tax": "15.00"}}).json()[
            "version"
        ]
        == 2
    )  # unchanged value: no correction, no decision
    assert (
        reviewer.patch(url, headers={"If-Match": "2"}, json={"fields": {"tax": "14"}}).status_code
        == 200
    )
    assert reviewer.post(f"{url}/approve", headers={"If-Match": "3"}).status_code == 200
    r = reviewer.post(f"{url}/reject", headers={"If-Match": "4"}, json={})
    assert r.status_code == 200
    r = reviewer.post(
        f"{url}/reject", headers={"If-Match": "5"}, json={"reason": " not an invoice "}
    )
    assert r.status_code == 200
    too_long = reviewer.post(f"{url}/reject", headers={"If-Match": "6"}, json={"reason": "x" * 501})
    assert too_long.status_code == 422
    h = reviewer.get(f"{url}/history").json()
    got = [(d["action"], d["reason"]) for d in h["decisions"]]
    assert got == [
        ("reject", "not an invoice"),
        ("reject", None),
        ("approve", None),
        ("correct", None),
    ]
    assert all(d["user_email"].startswith("t21-") for d in h["decisions"])
    assert [c["field_path"] for c in h["corrections"]] == ["tax"]  # reasons are not corrections
    # erasure removes the reason with the invoice; the audit rows (ids only) stay
    n = app_conn.execute(
        text("SELECT count(*) FROM corrections WHERE invoice_id = :i"), {"i": inv.id}
    ).scalar_one()
    assert n == 2


def test_reason_is_erased_with_the_file(
    admin: TestClient,
    reviewer: TestClient,
    seed: Callable[..., SimpleNamespace],
    app_conn: Connection,
) -> None:
    inv = seed()
    r = reviewer.post(
        f"/api/v1/invoices/{inv.id}/reject", headers={"If-Match": "1"}, json={"reason": "dup"}
    )
    assert r.status_code == 200
    assert admin.delete(f"/api/v1/files/{inv.file_id}").status_code == 204
    assert count(app_conn, "corrections", invoice_id=inv.id) == 0
    assert count(app_conn, "audit_log", action="invoice.reject", object_id=inv.id) == 1


def test_stats_extras(viewer: TestClient, seed: Callable[..., SimpleNamespace]) -> None:
    seed(issues=[("low_confidence", "warning", "total")])
    body = viewer.get("/api/v1/stats").json()
    assert body["invoices_total"] >= 1
    assert body["review_backlog"]["count"] >= 1 and body["review_backlog"]["oldest_created_at"]
    assert isinstance(body["failures_by_code"], dict)
    assert body["cost_usd_total"] is None or isinstance(body["cost_usd_total"], str)


# --- Task 21b fix round 1 ---------------------------------------------------------------------


def test_erasure_waits_for_the_duplicate_key_lock(
    admin: TestClient, seed: Callable[..., SimpleNamespace], app_url: str
) -> None:
    """Erasure re-checks counterpart duplicates, so it takes the same advisory locks as PATCH."""
    inv = seed(supplier_name="Lock Holder Ltd")
    key = f"{normalize_supplier('Lock Holder Ltd')}|{normalize_number(inv.invoice_number)}"
    engine = create_engine(app_url)
    try:
        with engine.connect() as holder, ThreadPoolExecutor(1) as pool:
            holder.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": key})
            pending = pool.submit(admin.delete, f"/api/v1/files/{inv.file_id}")
            time.sleep(1.0)
            assert not pending.done()  # waiting on the key lock
            holder.rollback()  # releases it
            assert pending.result(timeout=10).status_code == 204
    finally:
        engine.dispose()


def test_page_number_out_of_range(viewer: TestClient, invoice: SimpleNamespace) -> None:
    for n in ("0", str(2**31), "99999999999999999999"):
        r = viewer.get(f"/api/v1/files/{invoice.file_id}/pages/{n}/image")
        assert r.status_code in (404, 422), (n, r.status_code)


def test_reconcile_a_file_with_itself_is_refused(
    reviewer: TestClient, invoice: SimpleNamespace
) -> None:
    f = str(invoice.file_id)
    r = reviewer.post("/api/v1/reconciliations", json={"left_file_id": f, "right_file_id": f})
    assert r.status_code == 422 and r.json()["code"] == "invalid_request"


def test_confirm_keeps_a_human_decision(
    reviewer: TestClient, seed: Callable[..., SimpleNamespace]
) -> None:
    inv = seed(meta={"total": _meta(0.5)}, review_status="approved")
    r = reviewer.patch(
        f"/api/v1/invoices/{inv.id}", headers={"If-Match": "1"}, json={"confirm": ["total"]}
    )
    body = r.json()
    assert r.status_code == 200 and body["review_status"] == "approved"
    assert body["field_meta"]["total"]["source"] == "human"
    assert "low_confidence" not in codes(body)
    hist = reviewer.get(f"/api/v1/invoices/{inv.id}/history").json()["corrections"]
    assert [(c["field_path"], c["old_value"], c["new_value"]) for c in hist] == [
        ("total", "115.00", "115.00")
    ]
    # a real change still reopens it
    r = reviewer.patch(
        f"/api/v1/invoices/{inv.id}", headers={"If-Match": "2"}, json={"fields": {"tax": "1"}}
    )
    assert r.json()["review_status"] == "needs_review"


def test_list_orders(
    viewer: TestClient, seed: Callable[..., SimpleNamespace], app_conn: Connection
) -> None:
    sup = f"Order Co {uuid4().hex[:6]}"
    a = seed(supplier_name=sup)
    b = seed(supplier_name=sup, issues=[("low_confidence", "warning", "total")])
    c = seed(supplier_name=sup)

    def ids(**q: str) -> list[str]:
        r = viewer.get("/api/v1/invoices", params={"supplier": sup, **q})
        return [i["id"] for i in r.json()["items"]]

    assert ids() == [str(c.id), str(b.id), str(a.id)]  # newest first
    assert ids(sort="queue") == [str(b.id), str(a.id), str(c.id)]
    assert ids(needs_review="true") == [str(b.id)]
    # one file, several documents: document order (page_from, then id)
    did = app_conn.execute(
        text(
            "INSERT INTO documents (file_id, page_from, page_to, status) "
            "VALUES (:f, 3, 3, 'completed') RETURNING id"
        ),
        {"f": a.file_id},
    ).scalar_one()
    later = app_conn.execute(
        text("INSERT INTO invoices (document_id) VALUES (:d) RETURNING id"), {"d": did}
    ).scalar_one()
    app_conn.execute(
        text("UPDATE documents SET page_from = 5, page_to = 5 WHERE id = :d"), {"d": a.document_id}
    )
    r = viewer.get("/api/v1/invoices", params={"file_id": str(a.file_id)}).json()["items"]
    assert [i["id"] for i in r] == [str(later), str(a.id)]


def test_config_reports_the_worker(
    admin: TestClient, app_conn: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_conn.execute(text("DELETE FROM worker_settings"))
    try:
        own = admin.get("/api/v1/config").json()
        assert own["grounding_mode"] == "on" and own["ocr_engine"] in ("rapidocr", "paddleocr_vl")
        monkeypatch.setenv("SECOND_READER", "off")
        monkeypatch.setenv("GROUNDING_MODE", "off")
        monkeypatch.setenv("EVAL_MODE", "true")
        monkeypatch.setenv("LLM_CONCURRENCY", "4")
        monkeypatch.setenv("OCR_ENGINE", "paddleocr_vl")
        get_settings.cache_clear()
        asyncio.run(_publish())
        worker = admin.get("/api/v1/config").json()  # the api's own settings did not change
        assert set(worker) == set(own)
        assert (worker["second_reader"], worker["grounding_mode"], worker["llm_concurrency"]) == (
            "off",
            "off",
            4,
        )
        assert worker["ocr_engine"] == "paddleocr_vl"
        assert datetime.fromisoformat(worker["worker_settings_updated_at"])
        assert worker["build_id"] == own["build_id"]
        asyncio.run(_publish())  # an upsert: still one row
        n = app_conn.execute(text("SELECT count(*) FROM worker_settings")).scalar_one()
        assert n == 1
    finally:
        app_conn.execute(text("DELETE FROM worker_settings"))


async def _publish() -> None:
    try:
        await runtime.publish_worker_settings()
    finally:
        await get_sessionmaker().kw["bind"].dispose()  # its connections belong to this loop


def test_retention_survives_one_failed_erase(
    app: FastAPI,
    seed: Callable[..., SimpleNamespace],
    app_conn: Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bad, good = seed(), seed()
    app_conn.execute(
        text("UPDATE files SET created_at = now() - interval '40 days' WHERE id = ANY(:f)"),
        {"f": [bad.file_id, good.file_id]},
    )
    real = erasure.erase_file

    async def flaky(fid: UUID, user: UUID | None, ip: str | None) -> bool:
        if fid == bad.file_id:
            raise RuntimeError("boom")
        return await real(fid, user, ip)

    monkeypatch.setattr(cli, "erase_file", flaky)
    monkeypatch.setenv("RETENTION_DAYS", "30")
    get_settings.cache_clear()
    with pytest.raises(SystemExit) as e:
        cli.main(["retention"])
    assert e.value.code == 1
    assert count(app_conn, "invoices", id=good.id) == 0  # the run went on
    assert count(app_conn, "invoices", id=bad.id) == 1
