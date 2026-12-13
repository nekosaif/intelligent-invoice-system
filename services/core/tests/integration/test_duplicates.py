"""find_duplicates against the real schema (make up-test). No async plugin: each test drives
one event loop; everything runs in a transaction that is rolled back."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import date
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from docintel.pipeline.ground import normalize_number, normalize_supplier
from docintel.validation.rules import find_duplicates, lock_duplicate_key

pytestmark = pytest.mark.integration


async def make_invoice(
    s: AsyncSession,
    *,
    supplier: str,
    number: str,
    total: str = "10.00",
    date_: date = date(2026, 3, 4),
    file_sha: str | None = None,
) -> UUID:
    sha = file_sha or uuid4().hex
    fid = (
        await s.execute(
            text(
                "INSERT INTO files (sha256, original_name, size_bytes, blob_prefix) "
                "VALUES (:h, 'x.pdf', 1, 'p') RETURNING id"
            ),
            {"h": sha},
        )
    ).scalar_one()
    did = (
        await s.execute(
            text(
                "INSERT INTO documents (file_id, page_from, page_to) VALUES (:f, 1, 1) RETURNING id"
            ),
            {"f": fid},
        )
    ).scalar_one()
    inv_id: UUID = (
        await s.execute(
            text(
                "INSERT INTO invoices (document_id, supplier_name, invoice_number, supplier_norm, "
                "number_norm, "
                "total, invoice_date, created_at) VALUES (:d, :sn, :n, :s, :nn, :t, :dt, "
                "clock_timestamp()) RETURNING id"
            ),
            {
                "d": did,
                "sn": supplier,
                "n": number,
                "s": normalize_supplier(supplier),
                "nn": normalize_number(number),
                "t": Decimal(total),
                "dt": date_,
            },
        )
    ).scalar_one()
    return inv_id


def run(url: str, body: Callable[[AsyncSession], Awaitable[None]]) -> None:
    async def go() -> None:
        engine = create_async_engine(url)
        try:
            async with AsyncSession(engine) as s, s.begin():
                await body(s)
                await s.rollback()
        finally:
            await engine.dispose()

    asyncio.run(go())


def test_same_invoice_from_two_files_is_a_duplicate(migrated: None, app_url: str) -> None:
    async def body(s: AsyncSession) -> None:
        a = await make_invoice(s, file_sha="aaa", supplier="ACME Corp.", number="INV-1001")
        b = await make_invoice(s, file_sha="bbb", supplier="Acme Corp", number="inv 1001")
        assert await find_duplicates(s, a) == []
        dup = await find_duplicates(s, b)
        assert dup[0].code == "duplicate_invoice" and dup[0].details["original_invoice_id"] == str(
            a
        )

    run(app_url, body)


def test_one_character_off_is_a_possible_duplicate(migrated: None, app_url: str) -> None:
    async def body(s: AsyncSession) -> None:
        await make_invoice(s, supplier="Acme", number="INV-1001", total="50.00")
        b = await make_invoice(s, supplier="Acme", number="INV-1O01", total="50.00")
        assert [i.code for i in await find_duplicates(s, b)] == ["possible_duplicate"]

    run(app_url, body)


def test_null_number_or_supplier_never_duplicates(migrated: None, app_url: str) -> None:
    async def body(s: AsyncSession) -> None:
        await make_invoice(s, supplier="Acme", number="INV-7")
        b = await make_invoice(s, supplier="Acme", number="INV-7")
        await s.execute(text("UPDATE invoices SET number_norm = NULL WHERE id = :i"), {"i": b})
        assert await find_duplicates(s, b) == []

    run(app_url, body)


def test_concurrent_copies_serialize_on_the_lock(
    migrated: None, app_url: str, owner_conn: Connection
) -> None:
    """Reviewer's interleaving: both transactions start, the second must wait for the first
    (lock taken BEFORE inserting), and its copy is the duplicate."""
    sup, num = f"Race {uuid4().hex[:8]}", "R-1"
    sn, nn = normalize_supplier(sup), normalize_number(num)

    async def copy(
        engine: AsyncEngine, started: asyncio.Event | None, hold: float
    ) -> tuple[UUID, list[str]]:
        async with AsyncSession(engine) as s, s.begin():
            await lock_duplicate_key(s, sn, nn)
            if started:
                started.set()
            await asyncio.sleep(hold)
            i = await make_invoice(s, supplier=sup, number=num)
            return i, [x.code for x in await find_duplicates(s, i)]

    async def go() -> tuple[tuple[UUID, list[str]], tuple[UUID, list[str]]]:
        engine = create_async_engine(app_url)
        try:
            started = asyncio.Event()
            first = asyncio.create_task(copy(engine, started, 0.5))
            await started.wait()
            second = await copy(engine, None, 0)  # blocks until the first commits
            return await first, second
        finally:
            await engine.dispose()

    try:
        (a, codes_a), (b, codes_b) = asyncio.run(go())
        assert codes_a == [] and codes_b == ["duplicate_invoice"] and a < b
    finally:
        owner_conn.execute(
            text(
                "DELETE FROM files WHERE id IN (SELECT d.file_id FROM documents d JOIN invoices i "
                "ON i.document_id = d.id WHERE i.supplier_norm = :s)"
            ),
            {"s": sn},
        )
