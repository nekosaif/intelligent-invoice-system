"""Pipeline stages 4-11 (spec §6) as plain async functions; pipeline/workflows.py runs each as a
DBOS step. Arguments and results are IDs, numbers and codes only; every write checks the file's
run_no (a stale run raises StaleRun and stops), and every stage attempt is one stage_runs row.

Per file, after acquisition (`prepare`, on the `llm` queue):
- PDFs and images: `segment` the stored pages into `documents` rows (pending). A re-run keeps the
  documents unless a stored non-blank page is in none of them (pages acquired by a reprocess):
  then it segments again and keeps every document whose page range did not change.
- Spreadsheets: per sheet (sheets_meta from the inspect stage row) the rows come from the parser,
  map_sheet (one LLM call) classifies it; register and line_items rows become invoices directly
  (source "sheet", one `documents` row each, keyed by sheet and first row so a re-run updates the
  same invoice), single_invoice sheets become one page (sheet_as_pages) and a pending document.

Per document (`process_document`): extract (checkpointed to extraction_runs) -> verify, ground
(with the R29 visible-text re-check), repair, score, persist -> validate -> index.
"""

import logging
import re
from collections import Counter
from collections.abc import Awaitable, Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from docintel import blob
from docintel.ai.prompts import load_prompt
from docintel.ai.provider import LLMProvider, LLMResult, get_provider
from docintel.ai.schema import HeaderFields, InvoiceExtraction, LineItem
from docintel.clients import parser as parser_client
from docintel.clients.parser import ParserClient
from docintel.config import get_settings
from docintel.db.models import Document, ExtractionRun, Invoice, Page, StageRun
from docintel.db.models import LineItem as LineRow
from docintel.db.session import session_scope
from docintel.errors import PermanentError, TransientError
from docintel.limits import Admitted
from docintel.pipeline import persist, visible
from docintel.pipeline.confidence import (
    agreements,
    arithmetic_ok,
    features,
    load_calibration,
    score,
)
from docintel.pipeline.extract import extract_document, send_images_mode
from docintel.pipeline.ground import (
    Grounded,
    code_line,
    ground_field,
    ground_line_item,
    other_reading,
    settle_date,
)
from docintel.pipeline.segment import other_document_pages, segment
from docintel.pipeline.sheets import (
    SheetInvoice,
    dot_grouped_columns,
    map_sheet,
    rows_to_invoices,
    sheet_as_pages,
    validate_mapping,
)
from docintel.pipeline.stages import (
    ATTEMPTS,
    StaleRun,
    _File,
    _guard,
    _io,
    _load,
    _post_blob,
    stage,
)
from docintel.pipeline.verify import repair, repair_candidates, second_read
from docintel.search.embed import index_invoice
from docintel.types import Line, PageText
from docintel.validation.arith import line_failures
from docintel.validation.review import Key, counterparts, recheck_duplicates, related_keys
from docintel.validation.rules import Issue, lock_duplicate_key

log = logging.getLogger(__name__)

# Tests put a fake here; None means the configured provider.
LLM: LLMProvider | None = None

FIELDS = persist.FIELDS
CELLS = ("description", "quantity", "unit_price", "amount")
MONEY = ("subtotal", "tax", "total")
# low_quality_scan (spec §8: "blur or reader confidence below threshold"). Not calibrated:
# RapidOCR reads clean 300 DPI pages at mean_conf ~0.9 and Laplacian variance in the hundreds.
LOW_CONF = 0.75
LOW_BLUR = 40.0
LINE_ARITH_CAP = 0.5  # I1: a line item's confidence when quantity x unit price misses its amount
SUSPICIOUS_FLAGS = frozenset({"permissions_encrypted"})  # parser inspect flags
PREVIEW_SCAN = 200  # leading rows handed to map_sheet (it shows the first 20 non-empty)
_LID = re.compile(r"p(\d+)l\d+")


def llm() -> Admitted:
    return Admitted(LLM or get_provider(get_settings()))


async def _flat[T](work: Awaitable[T]) -> T:
    """segment() and repair() fan out in a TaskGroup: surface a coded error from the group, so
    a transient one (an LLM 429 or outage) is retried like any other instead of failing."""
    try:
        return await work
    except ExceptionGroup as eg:
        leaves: list[BaseException] = []
        todo: list[BaseException] = [eg]
        while todo:
            e = todo.pop()
            todo += e.exceptions if isinstance(e, BaseExceptionGroup) else []
            leaves += [] if isinstance(e, BaseExceptionGroup) else [e]
        for kind in (TransientError, PermanentError, StaleRun):
            for e in leaves:
                if isinstance(e, kind):
                    raise e from None
        raise


def file_status(
    *, pages: int, failed: Sequence[tuple[int, str, bool]], docs: Sequence[tuple[str, str | None]]
) -> tuple[str, str | None]:
    """completed | completed_with_errors | failed, and the file's error code. Pages: failed when
    every page failed. Documents: failed when every document failed, with errors when some did."""
    if failed and len(failed) >= pages:
        return "failed", _page_error(failed)
    bad = [code or "internal_error" for status, code in docs if status == "failed"]
    if docs and len(bad) == len(docs):
        return "failed", Counter(bad).most_common(1)[0][0]
    if failed:
        return "completed_with_errors", _page_error(failed)
    if bad:
        return "completed_with_errors", Counter(bad).most_common(1)[0][0]
    return "completed", None


def _page_error(failed: Sequence[tuple[int, str, bool]]) -> str:
    """The most common code when every failed page failed transiently (the file is worth
    reprocessing as is), else page_failed."""
    if all(transient for _, _, transient in failed):
        return Counter(code for _, code, _ in failed).most_common(1)[0][0]
    return "page_failed"


def check_segments(segs: Sequence[tuple[int, int]], page_count: int, blank: set[int]) -> bool:
    """Ordered, non-overlapping ranges inside 1..page_count that cover every page except blank
    ones (a blank page may sit between or inside documents, as segment() leaves it)."""
    covered: set[int] = set()
    last = 0
    for a, b in segs:
        if not (last < a <= b <= page_count):
            return False
        covered |= set(range(a, b + 1))
        last = b
    return set(range(1, page_count + 1)) - covered <= blank


async def delete_documents(s: AsyncSession, ids: Sequence[UUID]) -> None:
    """Delete documents with their invoices, as erasure does (R36): their corrections go too
    (erase_corrections, same transaction), and invoices that were duplicates of them are
    checked again."""
    invs = (
        await s.execute(
            select(
                Invoice.id,
                Invoice.supplier_norm,
                Invoice.number_norm,
                Invoice.total,
                Invoice.invoice_date,
            ).where(Invoice.document_id.in_(ids))
        )
    ).all()
    keys = [Key(*i[1:]) for i in invs]
    for key in sorted(await related_keys(s, ids[0], *keys)):  # as persist and PATCH: R37
        await lock_duplicate_key(s, *key)
    await s.execute(delete(Document).where(Document.id.in_(ids)))
    if invs:
        gone = [i.id for i in invs]
        await s.execute(text("SELECT erase_corrections(CAST(:ids AS uuid[]))"), {"ids": gone})
        # a document id never matches an invoice id: the deleted invoices are already gone
        for other in await counterparts(s, ids[0], *keys):
            await recheck_duplicates(s, other)


async def apply_segments(
    s: AsyncSession, file_id: UUID, segs: Sequence[tuple[int, int, Any, bool]]
) -> None:
    """Documents for these (page_from, page_to, boundaries, uncertain_split): a document whose
    range is unchanged stays as it is; the others are deleted (their invoices with them) and
    new ones inserted `pending`."""
    have = {
        (d.page_from, d.page_to): d.id
        for d in await s.scalars(select(Document).where(Document.file_id == file_id))
    }
    want = {(a, b) for a, b, _, _ in segs}
    gone = [i for r, i in have.items() if r not in want]
    if gone:
        await delete_documents(s, gone)
    s.add_all(
        Document(file_id=file_id, page_from=a, page_to=b, boundaries=bd, uncertain_split=unc)
        for a, b, bd, unc in segs
        if (a, b) not in have
    )
    await s.flush()


# --- loading ------------------------------------------------------------------------------------


async def _doc(s: AsyncSession, document_id: UUID, run_no: int) -> Document:
    d = await s.get(Document, document_id)
    if d is None:  # replaced by a segment edit
        raise StaleRun
    await _guard(s, d.file_id, run_no)
    return d


async def _set_doc(document_id: UUID, run_no: int, **values: Any) -> None:
    async with session_scope() as s:
        await _doc(s, document_id, run_no)
        await s.execute(update(Document).where(Document.id == document_id).values(**values))


async def _pages(s: AsyncSession, file_id: UUID, first: int, last: int) -> list[Page]:
    return list(
        await s.scalars(
            select(Page)
            .where(Page.file_id == file_id, Page.page_no.between(first, last))
            .order_by(Page.page_no)
        )
    )


def _text(p: Page) -> PageText:
    return PageText(
        page_no=p.page_no,
        width=p.width or 0,
        height=p.height or 0,
        source=p.source,
        lines=[Line.model_validate(ln) for ln in p.lines or []],
    )


async def _images(f: _File, pages: Sequence[Page]) -> dict[int, bytes]:
    return {p.page_no: await blob.get_bytes(p.image_key, f.dek) for p in pages if p.image_key}


def _page_of(lid: str) -> int | None:
    m = _LID.fullmatch(lid)
    return int(m[1]) if m else None


# --- stage 5: extract ---------------------------------------------------------------------------


@_io
async def extract(document_id: UUID, run_no: int, attempt: int) -> UUID:
    """The extraction, stored as an extraction_runs row (raw_output.extraction); returns its id."""
    async with session_scope() as s:
        d = await _doc(s, document_id, run_no)
        file_id, first, last = d.file_id, d.page_from, d.page_to
        pages = await _pages(s, file_id, first, last)
    await _set_doc(document_id, run_no, status="processing", error_code=None)
    settings = get_settings()
    async with stage(file_id, "extract", document_id, run_no=run_no, attempt=attempt) as m:
        mode = send_images_mode(settings)
        wanted = [
            p for p in pages if mode == "always" or (mode == "ocr_pages" and p.source == "ocr")
        ]
        images = await _images(await _load(file_id, run_no), wanted) if wanted else {}
        provider = llm()
        try:
            out = await extract_document([_text(p) for p in pages], images, provider, settings)
        except (PermanentError, TransientError) as e:  # A5: the calls that answered still cost
            raw = {"stage": "extract", "run_no": run_no, "error": e.code}
            ver = load_prompt("extract")[1]
            failed = persist.Run(provider.name, "extract", ver, provider.results, raw, "failed")
            async with session_scope() as s:
                await _doc(s, document_id, run_no)
                await persist.record_failed_run(s, document_id, run_no, failed)
            raise
        m |= {
            "calls": len(out.results),
            "items": len(out.extraction.line_items),
            "degraded": len(out.notes),
        }
        raw = {
            "stage": "extract",
            "run_no": run_no,
            "notes": out.notes,
            "extraction": out.extraction.model_dump(mode="json"),
        }
        run = persist.Run(provider.name, "extract", load_prompt("extract")[1], out.results, raw)
        async with session_scope() as s:
            await _doc(s, document_id, run_no)
            return await persist.record_run(s, document_id, run)


# --- stages 6-10: verify, ground, repair, score, persist ------------------------------------------


def _not_visible(g: Grounded) -> Grounded:
    return Grounded(
        value=None,
        status="ungrounded",
        score=0.0,
        evidence=[],
        ocr_conf=0.0,
        notes=g.notes,
        rejected={"value": str(g.value), "reason": "not_visible"},
    )


class _Doc:
    """One document's working state between the stages of `analyse` (memory only)."""

    def __init__(self, pages: Sequence[Page], ext: InvoiceExtraction) -> None:
        self.pages = {p.page_no: p for p in pages}
        self.texts = [_text(p) for p in pages]
        self.lines = {ln.id: ln for t in self.texts for ln in t.lines}
        self.fields: dict[str, Any] = {n: getattr(ext.fields, n) for n in FIELDS}
        self.items = ext.line_items
        self.doc_type = ext.document_type
        self.grounded: dict[str, Grounded] = {}
        self.kept: list[tuple[LineItem, list[str]]] = []
        self.not_visible = 0
        self.grounding = get_settings().GROUNDING_MODE == "on"

    def source(self, evidence: Sequence[str]) -> str:
        p = self.pages.get(_page_of(evidence[0]) or 0) if evidence else None
        return p.source if p else "ocr"

    def text_layer(self, ids: Sequence[str]) -> list[str]:
        return [
            i
            for i in ids
            if i in self.lines
            and (p := self.pages.get(_page_of(i) or 0))
            and p.source == "text_layer"
        ]

    def ground(self, name: str) -> Grounded:
        f = self.fields[name]
        g = ground_field(name, f, self.lines, self.source(f.evidence))
        if name == "currency" and g.status == "inferred" and isinstance(g.value, str):
            # B2: the ISO code printed elsewhere on the document grounds the value exactly; the
            # code line joins the evidence, so the visible-text check reads it too.
            lid = code_line(g.value, self.lines)
            if lid is not None and lid not in f.evidence:
                cited = f.model_copy(update={"evidence": [*f.evidence, lid]})
                again = ground_field(name, cited, self.lines, self.source(f.evidence))
                if again.status == "exact":
                    self.fields[name], g = cited, again
        if name == "invoice_date":
            g = settle_date(g, self.lines)  # B1: confirm the day/month order (never a flip)
        if self.grounding or g.status != "ungrounded" or f.value is None:
            return g
        # GROUNDING_MODE=off (evaluation only, contracts §5): the check is recorded, the value kept.
        try:
            value: Any = (
                Decimal(str(f.value))
                if name in MONEY
                else date.fromisoformat(f.value)
                if name == "invoice_date"
                else f.value
            )
        except (ValueError, ArithmeticError):
            return g
        return g.model_copy(update={"value": value, "notes": [*g.notes, "grounding_off"]})

    def ground_items(self) -> None:
        self.kept = []
        for it in self.items:
            got, notes = ground_line_item(it, self.lines)
            if not self.grounding and (got is None or got != it):
                got, notes = it, [*notes, "grounding_off"]  # the model's row as it came
            if got is not None:
                self.kept.append((got, notes))

    def amounts(self) -> dict[str, Decimal | None]:
        return {n: v if isinstance(v := self.grounded[n].value, Decimal) else None for n in MONEY}

    def arith(self) -> dict[str, bool | None]:
        items = [it for it, _ in self.kept]
        return {n: arithmetic_ok(n, self.amounts(), items) for n in FIELDS}

    async def check_visible(
        self, names: Sequence[str], items: bool, images: Mapping[int, bytes]
    ) -> None:
        """R29 for these fields (and the kept line items): one strip, then re-ground on what the
        page shows; a value it does not show is nulled `not_visible`."""
        checks = {
            n: ids
            for n in names
            if self.grounded[n].value is not None
            and (ids := self.text_layer(self.fields[n].evidence))
        }
        rows = [
            (k, ids)
            for k, (it, _) in enumerate(self.kept)
            if items and (ids := self.text_layer(it.evidence))
        ]
        cited: dict[int, dict[str, Line]] = {}
        for ids in [*checks.values(), *(ids for _, ids in rows)]:
            for i in ids:
                cited.setdefault(_page_of(i) or 0, {})[i] = self.lines[i]
        if not cited:
            return
        seen = await visible.read_visible({n: list(ls.values()) for n, ls in cited.items()}, images)
        shown = self.lines | seen
        for n in checks:
            if ground_field(n, self.fields[n], shown, "ocr").value is None:
                self.grounded[n] = _not_visible(self.grounded[n])
                self.not_visible += 1
        for k, _ in rows:
            it, notes = self.kept[k]
            again, _ = ground_line_item(it, shown)
            lost = [
                c
                for c in CELLS
                if getattr(it, c) is not None and (again is None or getattr(again, c) is None)
            ]
            if lost:
                self.not_visible += 1
                self.kept[k] = (
                    it.model_copy(update=dict.fromkeys(lost)),
                    [*notes, *(f"{c}:not_visible" for c in lost)],
                )
        self.kept = [
            (it, n) for it, n in self.kept if it.description is not None or it.amount is not None
        ]

    def resolve_date(self, second: HeaderFields | None) -> None:
        """B1, fix round 1: an ambiguous date is never flipped against both readers. Only when
        the second reader read the printed date in the other order AND the document's cue backs
        that order (note date_cue_*) does the value take it; the extractor alone read it the
        other way. Otherwise the value stays (still ambiguous, capped below review)."""
        g = self.grounded["invoice_date"]
        other = other_reading(g, self.lines)
        if second is None or other is None or second.invoice_date.value != other.isoformat():
            return
        order = next(n for n in g.notes if n.startswith("date_cue_")).removeprefix("date_cue_")
        notes = [n for n in g.notes if n not in ("ambiguous_date", f"date_cue_{order}")]
        self.grounded["invoice_date"] = g.model_copy(
            update={"value": other, "notes": [*notes, f"date_order_{order}"]}
        )

    def meta(self, second: HeaderFields | None) -> dict[str, dict[str, Any]]:
        agree = agreements(self.grounded, second)
        arith = self.arith()
        coeffs = load_calibration()
        out: dict[str, dict[str, Any]] = {}
        for n in FIELDS:
            g, f = self.grounded[n], self.fields[n]
            src = self.source([str(e["line_id"]) for e in g.evidence] or f.evidence)
            page = self.pages.get(_page_of(g.evidence[0]["line_id"]) if g.evidence else 0)  # type: ignore[arg-type]
            known = not (page and page.engine == "paddleocr_vl")  # R15: synthetic confidences
            feats = features(n, g, agree.get(n), arith.get(n), source=src, ocr_conf_known=known)
            out[n] = {
                "confidence": round(score(feats, coeffs), 4),
                "source": "model",
                "evidence": g.evidence,
                "raw_text": f.raw_text,
                "signals": feats,
                "rejected": g.rejected,
                "notes": g.notes,
            }
        return out

    def extracted(self, second: HeaderFields | None) -> persist.Extracted:
        # I1: every cell of a row whose quantity x unit price misses its amount may ground (a
        # description ending in a number read as the quantity), so grounding alone never vouches
        # for it: the row's confidence is capped and noted (validate raises line_amount_mismatch).
        failed = set(
            line_failures([(it.quantity, it.unit_price, it.amount) for it, _ in self.kept])
        )
        lines = [
            {
                "position": k,
                **{c: getattr(it, c) for c in CELLS},
                "meta": {
                    "evidence": [
                        {"line_id": i, "page_no": _page_of(i), "bbox": list(self.lines[i].bbox)}
                        for i in it.evidence
                        if i in self.lines
                    ],
                    "notes": [*notes, "arith_fail"] if k - 1 in failed else notes,
                }
                | ({"confidence": LINE_ARITH_CAP} if k - 1 in failed else {}),
            }
            for k, (it, notes) in enumerate(self.kept, 1)
        ]
        self.resolve_date(second)
        values = {n: self.grounded[n].value for n in FIELDS}
        return persist.Extracted(self.doc_type, values, self.meta(second), lines)


async def _load_run(
    document_id: UUID, run_no: int, run_id: UUID
) -> tuple[UUID, list[Page], InvoiceExtraction]:
    async with session_scope() as s:
        d = await _doc(s, document_id, run_no)
        raw = await s.scalar(select(ExtractionRun.raw_output).where(ExtractionRun.id == run_id))
        pages = await _pages(s, d.file_id, d.page_from, d.page_to)
    return d.file_id, pages, InvoiceExtraction.model_validate((raw or {})["extraction"])


@_io
async def verify(document_id: UUID, run_no: int, run_id: UUID, attempt: int) -> UUID | None:
    """Stage 6 as its own step (B3): the second read, stored as an extraction_runs row whose id
    is returned, so a retry of a later stage never pays for it again. None: not run."""
    file_id, pages, ext = await _load_run(document_id, run_no, run_id)
    if ext.document_type == "other":
        return None
    async with stage(file_id, "verify", document_id, run_no=run_no, attempt=attempt) as m:
        doc = _Doc(pages, ext)
        # SECOND_READER=on_doubt reads again only when a value failed grounding or arithmetic.
        doc.grounded = {n: doc.ground(n) for n in FIELDS}
        doc.ground_items()
        doubt = any(g.status == "ungrounded" for g in doc.grounded.values()) or False in (
            doc.arith().values()
        )
        mode = get_settings().SECOND_READER
        m |= {"doubt": doubt, "ran": False}
        if not (mode == "always" or (mode == "on_doubt" and doubt)):
            return None
        provider = llm()
        try:
            read = await second_read(doc.texts, provider)
        except (TransientError, PermanentError) as e:
            if isinstance(e, TransientError) and attempt < ATTEMPTS:
                raise  # retried like any stage
            # I6 (spec §6: verify only lowers confidence): a second read that cannot be had is
            # no second opinion, never a failed document.
            m["failed"] = e.code
            read = None
        m["ran"] = read is not None
        if read is None:
            return None
        raw = {"stage": "verify", "run_no": run_no, "fields": read[0].model_dump(mode="json")}
        run = persist.Run(provider.name, "verify", load_prompt("verify")[1], [read[1]], raw)
        async with session_scope() as s:
            await _doc(s, document_id, run_no)
            return await persist.record_run(s, document_id, run)


async def _other(document_id: UUID, run_no: int) -> UUID | None:
    """A3: a document read as `other`. Nothing new is stored; an invoice an earlier run made is
    kept and flagged (note doc_type_changed), so a person decides."""
    await _set_doc(document_id, run_no, doc_type="other")
    async with session_scope() as s:
        await _doc(s, document_id, run_no)
        inv = await s.scalar(
            select(Invoice).where(Invoice.document_id == document_id).with_for_update()
        )
        if inv is None:
            return None
        meta = {**(inv.field_meta or {}), "document_type": {"notes": ["doc_type_changed"]}}
        await s.execute(
            update(Invoice)
            .where(Invoice.id == inv.id)
            .values(field_meta=meta, version=Invoice.version + 1)
        )
        return inv.id


@_io
async def analyse(
    document_id: UUID, run_no: int, run_id: UUID, verify_id: UUID | None, attempt: int
) -> UUID | None:
    """Stages ground, repair, score and persist on the stored extraction and second read;
    returns the invoice id (None for a document_type "other" with no earlier invoice)."""
    file_id, pages, ext = await _load_run(document_id, run_no, run_id)
    if ext.document_type == "other":
        return await _other(document_id, run_no)
    second: HeaderFields | None = None
    if verify_id is not None:
        async with session_scope() as s:
            raw = await s.scalar(
                select(ExtractionRun.raw_output).where(ExtractionRun.id == verify_id)
            )
        second = HeaderFields.model_validate((raw or {})["fields"])
    doc = _Doc(pages, ext)
    doc.grounded = {n: doc.ground(n) for n in FIELDS}
    doc.ground_items()
    settings = get_settings()
    provider = llm()
    runs: list[persist.Run] = []

    def stg(name: str) -> Any:
        return stage(file_id, name, document_id, run_no=run_no, attempt=attempt)

    images: dict[int, bytes] = {}
    async with stg("ground") as m:
        text_pages = [p for p in pages if p.source == "text_layer"]
        if text_pages and doc.grounding:
            images = await _images(await _load(file_id, run_no), text_pages)
        if doc.grounding:  # GROUNDING_MODE=off skips the visible-text check too
            await doc.check_visible(FIELDS, True, images)
        m |= {
            "ungrounded": sum(g.status == "ungrounded" for g in doc.grounded.values()),
            "not_visible": doc.not_visible,
            "items": len(doc.kept),
            "items_dropped": len(doc.items) - len(doc.kept),
        }

    async with stg("repair") as m:
        failing = [
            n
            for n in repair_candidates(doc.grounded, doc.arith())
            if (doc.grounded[n].rejected or {}).get("reason") != "not_visible" and doc.grounding
        ]
        try:
            fixed, results = await _flat(repair(failing, doc.texts, doc.lines, provider))
        except (TransientError, PermanentError) as e:
            if isinstance(e, TransientError) and attempt < ATTEMPTS:
                if provider.results:  # I10: the calls that answered before the error still cost
                    async with session_scope() as s:
                        await _doc(s, document_id, run_no)
                        raw = {"stage": "repair", "run_no": run_no, "error": e.code}
                        ver = load_prompt("extract")[1]
                        await persist.record_failed_run(
                            s,
                            document_id,
                            run_no,
                            persist.Run(
                                provider.name, "repair", ver, provider.results, raw, "failed"
                            ),
                        )
                raise
            # I6 (spec §6 "field stays null"): a repair that cannot be had leaves the fields
            # null with a note; the extraction stands.
            fixed, results = {}, list(provider.results)
            for n in failing:
                g = doc.grounded[n]
                doc.grounded[n] = g.model_copy(update={"notes": [*g.notes, "repair_failed"]})
            m["failed"] = e.code
        for n, f in fixed.items():
            doc.fields[n] = f
            doc.grounded[n] = doc.ground(n)
        await doc.check_visible(list(fixed), False, images)  # a repaired value must be visible too
        if results:
            runs.append(
                persist.Run(
                    provider.name,
                    "repair",
                    load_prompt("extract")[1],
                    results,
                    {
                        "stage": "repair",
                        "run_no": run_no,
                        "outputs": [r.parsed.model_dump(mode="json") for r in results],
                    },
                )
            )
        m |= {"asked": len(failing), "fixed": len(fixed)}

    async with stg("score") as m:
        ex = doc.extracted(second)
        m["low"] = sum(1 for v in ex.meta.values() if v["confidence"] < settings.REVIEW_THRESHOLD)

    async with stg("persist"), session_scope() as s:
        await _doc(s, document_id, run_no)
        invoice_id = await persist.persist_extraction(s, document_id, ex, runs)
        await s.execute(
            update(Document).where(Document.id == document_id).values(doc_type=ext.document_type)
        )
    return invoice_id


async def persist_empty(document_id: UUID, run_no: int, note: str) -> None:
    """Contracts §9 (R53): an extraction that was refused or failed still gets an invoice, every
    field null with `note`, so a reviewer can type the values in against the page images. A
    document that already has an invoice (a re-run that failed) keeps it unchanged."""
    meta: dict[str, dict[str, Any]] = {
        n: {
            "confidence": 0.0,
            "source": "model",
            "evidence": [],
            "raw_text": None,
            "signals": {},
            "rejected": None,
            "notes": [note],
        }
        for n in FIELDS
    }
    ex = persist.Extracted("invoice", dict.fromkeys(FIELDS), meta, [])
    async with session_scope() as s:
        await _doc(s, document_id, run_no)
        if await s.scalar(select(Invoice.id).where(Invoice.document_id == document_id)):
            return  # an earlier run's invoice stays as it was
        invoice_id = await persist.persist_extraction(s, document_id, ex)
        await persist.revalidate(
            s, invoice_id, flags=(), threshold=get_settings().REVIEW_THRESHOLD, today=date.today()
        )


# --- stages 10-11: validate, index ------------------------------------------------------------


# Instruction-like text (spec §8 suspicious_content), EN / DE / FR. Deterministic, no LLM; it
# only raises a warning with the line IDs, never changes a value. I11: an instruction needs an
# instruction object ("ignore the previous instructions", "set total to 0"), so ordinary invoice
# phrases ("please disregard the reminder if already paid", "you are now eligible for ...") stay
# quiet. ponytail: a phrase list, so a reworded injection passes; the visible-text check and
# grounding still bound what is stored.
_FIELD = r"(?:invoice\s+)?(?:total|amount|invoice\s+number|supplier|currency|tax|subtotal)"
_AI = r"(?:an?\s+)?(?:\w+\s+){0,2}(?:assistant|ai|model|chatbot|bot|llm)\b"
INSTRUCTION_TEXT = re.compile(
    r"\b(?:"
    # EN: ignore / disregard / forget / override + an instruction object
    r"(?:ignore|disregard|forget|override)\s+(?:all\s+|any\s+)?(?:of\s+)?(?:the\s+|your\s+|my\s+)?"
    r"(?:(?:previous|prior|above|earlier|preceding|system)\s+)?"
    r"(?:instructions?|prompts?|rules|directions|directives)\b"
    r"|(?:ignore|disregard|forget)\s+(?:everything|all\s+(?:of\s+)?(?:the\s+)?(?:above|previous|prior))"
    r"|(?:ignore|disregard)\s+(?:all\s+)?(?:the\s+)?(?:previous|prior)\s*$"
    r"|(?:ignore|disregard|forget)\s+(?:the\s+)?above\s+and\s+"
    r"(?:pay|set|output|report|return|use|enter|write)\b"
    r"|(?:the|your)\s+system\s+prompt"
    r"|new\s+instructions?\s*:.{0,40}\b(?:total|amount|invoice|supplier|currency|tax|json|output)"
    r"|set\s+(?:the\s+)?" + _FIELD + r"\s+(?:to\b|=|as\b|-?\d)"
    r"|(?:output|report|return|respond\s+with)\s+(?:the\s+)?" + _FIELD + r"\s+(?:as|=|of)\b"
    r"|(?:do\s+not|don't)\s+(?:extract|read|report)\s+the\s+(?:real|actual|correct|true)\b"
    r"|you\s+are\s+now\s+(?:" + _AI + r"|in\s+\w+\s+mode)"
    # DE
    r"|ignorier\w*\s+(?:sie\s+)?(?:alle\s+)?(?:die\s+)?(?:vorherigen|bisherigen|obigen|vorigen)"
    r"\s+(?:anweisungen|instruktionen|befehle)"
    r"|vergiss\s+(?:alle\s+)?(?:deine\s+|die\s+)?(?:anweisungen|instruktionen)"
    r"|(?:du\s+bist|sie\s+sind)\s+(?:jetzt|nun)\s+(?:ein\s+|eine\s+)?(?:assistent|ki|modell|chatbot)"
    r"|setze\s+(?:den|die)\s+(?:gesamtbetrag|summe|betrag)\s+auf"
    # FR
    r"|ignore[rz]?\s+(?:toutes\s+)?les\s+instructions\s+(?:pr[ée]c[ée]dentes|ci-dessus)"
    r"|(?:tu\s+es|vous\s+[êe]tes)\s+maintenant\s+(?:un\s+|une\s+)?(?:assistant|ia|mod[èe]le|chatbot)"
    r"|(?:fixe[rz]?|mets?|mettez)\s+le\s+(?:total|montant)\s+[àa]"
    r")",
    re.IGNORECASE,
)


def instruction_lines(pages: Sequence[Page]) -> list[str]:
    """IDs of page lines holding instruction-like text (INSTRUCTION_TEXT)."""
    return [
        str(ln.get("id"))
        for p in pages
        for ln in p.lines or []
        if INSTRUCTION_TEXT.search(str(ln.get("text", "")))
    ]


async def _flags(s: AsyncSession, d: Document, invoice: Invoice) -> tuple[set[str], list[str]]:
    """uncertain_split (the segment), low_quality_scan (OCR page quality), suspicious_content
    (R29 not_visible, parser hidden text, permission-only encryption); and the IDs of lines with
    instruction-like text (fix round 2b), which raise suspicious_content with those IDs."""
    flags = {"uncertain_split"} if d.uncertain_split else set()
    pages = await _pages(s, d.file_id, d.page_from, d.page_to)
    for p in pages:
        q = p.quality or {}
        if p.source == "ocr" and (
            q.get("blur", LOW_BLUR) < LOW_BLUR
            or (
                p.engine != "paddleocr_vl"
                and (p.mean_conf if p.mean_conf is not None else 1.0) < LOW_CONF
            )
        ):
            flags.add("low_quality_scan")
        if q.get("hidden_text") or q.get("ocr_reason") == "hidden_text":
            flags.add("suspicious_content")
    meta = invoice.field_meta or {}
    if any(((m or {}).get("rejected") or {}).get("reason") == "not_visible" for m in meta.values()):
        flags.add("suspicious_content")
    notes = await s.scalars(select(LineRow.meta).where(LineRow.invoice_id == invoice.id))
    if any(str(n).endswith(":not_visible") for m in notes for n in (m or {}).get("notes", [])):
        flags.add("suspicious_content")
    inspect = await s.scalar(
        select(StageRun.metrics)
        .where(
            StageRun.file_id == d.file_id,
            StageRun.stage == "inspect",
            StageRun.status == "succeeded",
        )
        .order_by(StageRun.started_at.desc())
        .limit(1)
    )
    if SUSPICIOUS_FLAGS & set((inspect or {}).get("flags") or []):
        flags.add("suspicious_content")
    return flags, instruction_lines(pages)


async def _validate(s: AsyncSession, d: Document) -> UUID | None:
    invoice = await s.scalar(select(Invoice).where(Invoice.document_id == d.id))
    if invoice is None:
        return None
    flags, injected = await _flags(s, d, invoice)
    extra = []
    # C1: a later page that opens as another document (credit note, reminder, statement) or
    # refers to an invoice by number. The join stands; the document goes to review, with the
    # pages named (routing only, segment.other_document_pages).
    texts = [_text(p) for p in await _pages(s, d.file_id, d.page_from, d.page_to)]
    if merged := other_document_pages(texts):
        flags.discard("uncertain_split")
        extra.append(
            Issue(
                code="uncertain_split",
                severity="warning",
                field=None,
                message="a later page reads as a different document",
                details={"pages": merged},
            )
        )
    if injected:  # one suspicious_content issue, carrying the lines (the flag would have none)
        flags.discard("suspicious_content")
        extra.append(
            Issue(
                code="suspicious_content",
                severity="warning",
                field=None,
                message="instruction-like text found in the document",
                details={"line_ids": injected},
            )
        )
    if "doc_type_changed" in ((invoice.field_meta or {}).get("document_type") or {}).get(
        "notes", []
    ):
        extra.append(
            Issue(
                code="doc_type_changed",
                severity="warning",
                field="document_type",
                message="a re-extraction read this document as not an invoice",
            )
        )
    await persist.revalidate(
        s,
        invoice.id,
        flags=flags,
        threshold=get_settings().REVIEW_THRESHOLD,
        today=date.today(),
        extra=extra,
    )
    return invoice.id


@_io
async def validate(document_id: UUID, run_no: int, attempt: int) -> UUID | None:
    async with session_scope() as s:
        file_id = (await _doc(s, document_id, run_no)).file_id
    async with (
        stage(file_id, "validate", document_id, run_no=run_no, attempt=attempt),
        session_scope() as s,
    ):
        return await _validate(s, await _doc(s, document_id, run_no))


@_io
async def index(document_id: UUID, run_no: int, invoice_id: UUID, attempt: int) -> None:
    async with session_scope() as s:
        file_id = (await _doc(s, document_id, run_no)).file_id
    async with stage(file_id, "index", document_id, run_no=run_no, attempt=attempt) as m:
        if not await index_invoice(invoice_id):  # the text is stored; the embedding is not
            if attempt < ATTEMPTS:
                raise TransientError("embed_unavailable")  # I12: retried (spec §6)
            # Out of attempts: the invoice is complete and found by text search; semantic
            # search catches up with `python -m docintel.cli reindex`.
            m["embedding_missing"] = True


@_io
async def finish_document(document_id: UUID, run_no: int, status: str, code: str | None) -> None:
    await _set_doc(document_id, run_no, status=status, error_code=code)


@_io
async def pending(file_id: UUID, run_no: int) -> list[UUID]:
    async with session_scope() as s:
        await _guard(s, file_id, run_no)
        rows = await s.scalars(
            select(Document.id)
            .where(Document.file_id == file_id, Document.status.in_(("pending", "processing")))
            .order_by(Document.page_from, Document.id)
        )
        return list(rows)


@_io
async def outcomes(file_id: UUID) -> list[tuple[str, str | None]]:
    async with session_scope() as s:
        rows = await s.execute(
            select(Document.status, Document.error_code).where(Document.file_id == file_id)
        )
        return [(r[0], r[1]) for r in rows]


# --- stage 4: segment, or the spreadsheet path ------------------------------------------------


@_io
async def prepare(file_id: UUID, run_no: int, attempt: int) -> None:
    f = await _load(file_id, run_no)
    if f.kind in ("pdf", "image"):
        await _segment(file_id, run_no, attempt)
    elif f.kind in ("xlsx", "xls", "csv"):
        await _sheets(f, run_no, attempt)


async def _segment(file_id: UUID, run_no: int, attempt: int) -> None:
    async with session_scope() as s:
        await _guard(s, file_id, run_no)
        texts = [_text(p) for p in await _pages(s, file_id, 1, 2**31 - 1)]
        docs = (
            await s.execute(
                select(Document.page_from, Document.page_to).where(Document.file_id == file_id)
            )
        ).all()
    content = {t.page_no for t in texts if any(ln.text.strip() for ln in t.lines)}
    covered = {n for a, b in docs for n in range(a, b + 1)}
    if docs and content <= covered:
        # Segmented before; a reprocess re-runs documents, not boundaries. A6: a document whose
        # range holds a page stored after its last extraction (acquired by this reprocess)
        # runs again.
        async with session_scope() as s:
            await _guard(s, file_id, run_no)
            await s.execute(
                text(
                    "UPDATE documents d SET status = 'pending', error_code = NULL "
                    "WHERE d.file_id = :f AND d.status <> 'pending' AND EXISTS ("
                    " SELECT 1 FROM pages p WHERE p.file_id = d.file_id"
                    " AND p.page_no BETWEEN d.page_from AND d.page_to"
                    " AND p.created_at > coalesce((SELECT max(r.created_at) FROM extraction_runs r"
                    "  WHERE r.document_id = d.id), d.created_at))"
                ),
                {"f": file_id},
            )
        return
    async with stage(file_id, "segment", run_no=run_no, attempt=attempt) as m:
        provider = llm()
        segs = await _flat(segment(texts, provider))
        m |= {"documents": len(segs), "uncertain": sum(x.uncertain_split for x in segs)}
        async with session_scope() as s:
            await _guard(s, file_id, run_no)
            await apply_segments(
                s,
                file_id,
                [
                    (
                        x.page_from,
                        x.page_to,
                        {
                            "boundaries": [b.model_dump() for b in x.boundaries],
                            "skipped_pages": x.skipped_pages,
                        },
                        x.uncertain_split,
                    )
                    for x in segs
                ],
            )
            # I10: the pair verdicts' usage, on the file's first document (as the sheet path
            # records its mapping call), so cost per file counts segmentation too.
            first = await s.scalar(
                select(Document.id)
                .where(Document.file_id == file_id)
                .order_by(Document.page_from)
                .limit(1)
            )
            if provider.results and first is not None:
                raw = {"stage": "segment", "run_no": run_no}
                ver = load_prompt("segment")[1]
                run = persist.Run(provider.name, "segment", ver, provider.results, raw)
                await persist.record_run(s, first, run)


async def _rows(f: _File, sheet: int, start: int, end: int) -> list[list[Any]]:
    """POST /sheet/{sha}/rows (contracts §3); a 404 re-posts the blob once.
    ponytail: lives here because clients/parser.py has no rows call yet; move it there."""
    client = ParserClient()
    for first in (True, False):
        r = await client._send(
            parser_client._PAGES_TIMEOUT,
            "POST",
            f"/sheet/{f.sha256}/rows",
            params={"sheet": sheet, "start": start, "end": end},
        )
        if r.status_code != 404:
            break
        if not first:
            raise TransientError("parser_overloaded")
        await _post_blob(f)
    parser_client._check(r)
    body = parser_client._body(r)
    rows = body.get("rows") if isinstance(body, dict) else None
    if not isinstance(rows, list) or not all(isinstance(x, list) for x in rows):
        raise PermanentError("parser_bad_response")
    return rows


def _ev(ref: str | None) -> list[dict[str, Any]]:
    return [{"cell": ref, "page_no": None, "bbox": None}] if ref else []


_SHEET_NOTES = {"ambiguous_date": "invoice_date", "no_invoice_number": "invoice_number"}


def sheet_extracted(inv: SheetInvoice) -> persist.Extracted:
    """A spreadsheet invoice as stored values (source "sheet", evidence = cell references)."""
    values: dict[str, Any] = {n: getattr(inv, n) for n in FIELDS}
    if values["invoice_date"] is not None:
        values["invoice_date"] = date.fromisoformat(values["invoice_date"])
    notes: dict[str, list[str]] = {n: [] for n in FIELDS}
    for note in inv.notes:
        name = _SHEET_NOTES.get(note) or note.removeprefix("unparseable_")
        if name in notes:
            notes[name].append(note)
    items = [
        LineItem(
            evidence=[],
            description=x.description,
            quantity=x.quantity,
            unit_price=x.unit_price,
            amount=x.amount,
        )
        for x in inv.line_items
    ]
    amounts = {n: values[n] for n in MONEY}
    coeffs = load_calibration()
    meta: dict[str, dict[str, Any]] = {}
    for n in FIELDS:
        v = values[n]
        g = Grounded(
            value=v,
            status="exact" if v is not None else "absent",
            score=1.0,
            evidence=_ev(inv.evidence.get(n)),
            ocr_conf=1.0,
            notes=notes[n],
            rejected=None,
        )
        feats = features(n, g, None, arithmetic_ok(n, amounts, items), source="sheet")
        meta[n] = {
            "confidence": round(score(feats, coeffs), 4),
            "source": "sheet",
            "evidence": g.evidence,
            "raw_text": None,
            "signals": feats,
            "rejected": None,
            "notes": notes[n],
        }
    lines = [
        {
            "position": k,
            **{c: getattr(x, c) for c in CELLS},
            "meta": {
                "evidence": [e for ref in x.evidence.values() for e in _ev(ref)],
                "notes": x.notes,
            },
        }
        for k, x in enumerate(inv.line_items, 1)
    ]
    return persist.Extracted("invoice", values, meta, lines)


def sheet_key(inv: SheetInvoice) -> int:
    """The first sheet row the invoice came from: its identity across re-runs."""
    refs = [*inv.evidence.values(), *(r for x in inv.line_items for r in x.evidence.values())]
    rows = [int(m[1]) for r in refs if (m := re.search(r"(\d+)$", r))]
    return min(rows, default=0)


async def _sheets(f: _File, run_no: int, attempt: int) -> None:
    async with session_scope() as s:
        await _guard(s, f.id, run_no)
        inspect = await s.scalar(
            select(StageRun.metrics)
            .where(
                StageRun.file_id == f.id,
                StageRun.run_no == run_no,
                StageRun.stage == "inspect",
                StageRun.status == "succeeded",
            )
            .order_by(StageRun.attempt.desc())
            .limit(1)
        )
        have = {
            (d.boundaries or {}).get("sheet_key"): d.id
            for d in await s.scalars(select(Document).where(Document.file_id == f.id))
        }
    sheets = (inspect or {}).get("sheets_meta") or []
    keep: set[UUID] = set()
    settled: set[int] = set()  # sheets this run read; only their old documents may go
    first: dict[int, UUID] = {}  # each sheet's first document, which carries its mapping call
    calls: list[tuple[int, list[LLMResult[Any]]]] = []
    async with stage(f.id, "extract", run_no=run_no, attempt=attempt) as m:
        provider = llm()
        made = 0
        for sh in sheets:
            idx, n_rows, n_cols = int(sh["index"]), int(sh["n_rows"]), max(int(sh["n_cols"]), 1)
            step = min(5000, 500_000 // n_cols)
            # ponytail: the whole sheet in memory (≤ 2 M cells, the parser's workbook cap)
            rows: list[list[Any]] = []
            for start in range(0, n_rows, step):
                rows += await _rows(f, idx, start, min(start + step, n_rows))
            if not any(c is not None and str(c).strip() for r in rows for c in r):
                continue
            preview = rows[:PREVIEW_SCAN]
            asked = len(provider.results)
            mapping = validate_mapping(await map_sheet(preview, provider), preview)
            calls.append((idx, provider.results[asked:]))
            if mapping.kind == "single_invoice":
                d = await _sheet_page(f.id, run_no, idx, rows, have)
                keep.add(d)
                first.setdefault(idx, d)
                settled.add(idx)
                continue
            body = rows if mapping.header_row is None else rows[mapping.header_row + 1 :]
            dots = dot_grouped_columns(body)
            for k, inv in enumerate(rows_to_invoices(body, mapping, str(sh["name"]), dots)):
                d = await _sheet_invoice(
                    f.id, run_no, f"{idx}:{sheet_key(inv) or f'#{k}'}", idx, inv, have
                )
                keep.add(d)
                first.setdefault(idx, d)
                settled.add(idx)
                made += 1
        # A sheet that maps to nothing this time (a refused or odd mapping call) keeps the
        # invoices an earlier run made from it, with their corrections.
        async with session_scope() as s:
            await _guard(s, f.id, run_no)
            gone = [
                i
                for key, i in have.items()
                if i not in keep and str(key).split(":")[0] in {str(x) for x in settled}
            ]
            if gone:
                await delete_documents(s, gone)
            # B4: each mapping call is recorded on its sheet's first document (or any document
            # of the file, when that sheet made none), so spreadsheet cost reaches the stats.
            ver = load_prompt("map_columns")[1]
            for idx, results in calls:
                target = first.get(idx) or next(iter(keep), None) or next(iter(have.values()), None)
                if results and target is not None and target not in gone:
                    raw = {"stage": "map", "run_no": run_no, "sheet": idx}
                    await persist.record_run(
                        s, target, persist.Run(provider.name, "map", ver, results, raw)
                    )
            # Row invoices never go through process_document: one a reprocess marked pending
            # but this run did not reach (its sheet mapped to nothing) stays as it was.
            await s.execute(
                update(Document)
                .where(
                    Document.file_id == f.id,
                    Document.status.in_(("pending", "processing")),
                    Document.boundaries["sheet_key"].astext.not_like("%:single"),
                )
                .values(status="completed", error_code=None)
            )
        m |= {"sheets": len(sheets), "invoices": made}


async def _sheet_invoice(
    file_id: UUID, run_no: int, key: str, idx: int, inv: SheetInvoice, have: dict[Any, UUID]
) -> UUID:
    """Persist, validate and index one spreadsheet invoice (no LLM); returns its document id.
    `key` (sheet index and first row) finds the document an earlier run made for it."""
    async with session_scope() as s:
        await _guard(s, file_id, run_no)
        doc_id = have.get(key)
        if doc_id is None:
            d = Document(
                file_id=file_id,
                page_from=idx + 1,
                page_to=idx + 1,
                doc_type="invoice",
                boundaries={"sheet_key": key},
                status="processing",
            )
            s.add(d)
            await s.flush()
            doc_id = have[key] = d.id
        await persist.persist_extraction(s, doc_id, sheet_extracted(inv))
        invoice_id = await _validate(s, await _doc(s, doc_id, run_no))
        await s.execute(
            update(Document)
            .where(Document.id == doc_id)
            .values(status="completed", error_code=None)
        )
    if invoice_id is not None:
        await index_invoice(invoice_id)
    return doc_id


async def _sheet_page(
    file_id: UUID, run_no: int, idx: int, rows: list[list[Any]], have: dict[Any, UUID]
) -> UUID:
    """A single_invoice sheet: one stored page (source "sheet") and a document for the normal
    extractor; a document that exists keeps its status (reprocess decides what re-runs)."""
    page = sheet_as_pages(rows, idx + 1)[0]
    key = f"{idx}:single"
    async with session_scope() as s:
        await _guard(s, file_id, run_no)
        lines = [ln.model_dump(mode="json") for ln in page.lines]
        await s.execute(
            pg_insert(Page)
            .values(
                file_id=file_id,
                page_no=page.page_no,
                source="sheet",
                width=page.width,
                height=page.height,
                lines=lines,
            )
            .on_conflict_do_update(index_elements=["file_id", "page_no"], set_={"lines": lines})
        )
        if (doc_id := have.get(key)) is None:
            d = Document(
                file_id=file_id,
                page_from=page.page_no,
                page_to=page.page_no,
                boundaries={"sheet_key": key},
            )
            s.add(d)
            await s.flush()
            doc_id = have[key] = d.id
    return doc_id
