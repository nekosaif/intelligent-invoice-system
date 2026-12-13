"""Durable workflows on DBOS Transact 3.7 (stack-verification §2). The worker entrypoint is
`python -m docintel.pipeline.workflows`; the API only enqueues through `DBOSClient`.

DBOS stores workflow arguments, step results and step errors in its system tables, so they
carry IDs, numbers and error codes only, never document text or file names (spec §6, §14).

Queues (contracts §3-4), global limits so they hold across worker processes:
- `files` 4 and `large_files` 2: `process_file`, chosen at upload by size (> 100 MB ->
  `large_files`, which bounds parser cache use from the inspect POST through the last batch).
- `ocr` 4: `acquire_batch`, ≤ 8 pages each, pages one after another inside a batch, so at most
  4 OCR calls are in flight in total.
  Fairness: each file has at most ONE batch queued or running at a time (the parent awaits it
  before enqueueing the next), so the FIFO queue serves files round-robin and one 2000-page
  scan cannot starve the others. That also runs a file's batches sequentially, as the parser
  cache rules want after an eviction.
  ponytail: a file alone uses 1 of the 4 OCR slots; if single-file latency matters, enqueue
  all batches at once with SetEnqueueOptions(priority=batch_index + 1): DBOS dequeues by
  (priority, created_at), so batch k of every file still runs before batch k+1 of any.
- `llm` (LLM_CONCURRENCY workflows; every call inside them also passes the worker's LLM gate,
  limits.py: LLM_CONCURRENCY in flight, LLM_RPM starts per minute): `prepare_documents`
  (segmentation, or the spreadsheet path) and one `process_document` per document, awaited in turn;
  nothing on `llm` awaits another `llm` workflow, so a full queue cannot deadlock. They are
  awaited by `file_documents`, an unqueued workflow process_file starts after acquisition, so
  a file's files / large_files slot is free while its documents wait for the LLM.

Per document (`process_document`, id doc:{document_id}:{run_no}): extract -> verify, ground,
repair, score, persist -> validate -> index (pipeline/document.py). A document that fails is
`failed` with its code; it never fails the file (file status: document.file_status).
"""

import asyncio
import logging
import threading
from collections.abc import Awaitable, Callable
from functools import lru_cache
from typing import Any
from uuid import UUID

from dbos import DBOS, DBOSClient, SetWorkflowID
from sqlalchemy import make_url

from docintel import runtime
from docintel.config import get_settings
from docintel.db.session import get_sessionmaker
from docintel.errors import PermanentError, TransientError
from docintel.logging import configure_logging
from docintel.pipeline import document, stages
from docintel.pipeline.stages import StaleRun
from docintel.search import requests as search_requests

log = logging.getLogger(__name__)

# ponytail: pinned so pending workflows recover across deploys; bump it when a change makes
# recorded step histories incompatible (DBOS then leaves older workflows to older workers).
APP_VERSION = "2"  # 2: verify is its own step (Task 18 fix round 1)
FILES, LARGE_FILES, OCR, LLM = "files", "large_files", "ocr", "llm"
LARGE_BYTES = 100 * 1024 * 1024
BATCH = 8  # pages per acquire_batch (the parser's per-request maximum)
# Permanent errors that are our side's fault, not the file's: the file is `failed`, not `rejected`.
OUR_FAULTS = frozenset(
    {
        "parser_bad_response",
        "parser_bad_request",
        "blob_mismatch",
        "ocr_bad_response",
        "ocr_bad_request",
        "not_paged",
        "internal_error",  # _coded: a bug on our side, not a bad file
    }
)


def queue_for(size_bytes: int) -> str:
    return LARGE_FILES if size_bytes > LARGE_BYTES else FILES


def system_db_url() -> str:
    """The DBOS system database: DATABASE_URL's server and role, database docintel_dbos."""
    url = make_url(get_settings().DATABASE_URL).set(database="docintel_dbos")
    return url.render_as_string(hide_password=False)


@lru_cache
def dbos_client() -> DBOSClient:
    return DBOSClient(system_database_url=system_db_url())


async def enqueue_file(file_id: UUID, run_no: int, size_bytes: int) -> None:
    """Start `process_file` for this run. Idempotent: the workflow ID is fixed per run."""
    await dbos_client().enqueue_async(
        {
            "queue_name": queue_for(size_bytes),
            "workflow_name": "process_file",
            "workflow_id": f"file:{file_id}:{run_no}",
        },
        file_id,
        run_no,
    )


# One DBOS step per stage attempt; the workflow body retries (durable sleep between attempts).
@DBOS.step(name="inspect")
async def inspect_step(file_id: UUID, run_no: int, attempt: int) -> int:
    return await _coded(stages.inspect(file_id, run_no, attempt))


@DBOS.step(name="acquire")
async def acquire_step(file_id: UUID, run_no: int, start: int, end: int, attempt: int) -> None:
    await _coded(stages.acquire(file_id, run_no, start, end, attempt))


@DBOS.step(name="missing")
async def missing_step(file_id: UUID, start: int, end: int) -> list[int]:
    return await _coded(stages.missing(file_id, start, end))


@DBOS.step(name="finish")
async def finish_step(file_id: UUID, run_no: int, status: str, error_code: str | None) -> None:
    await _coded(stages.finish(file_id, run_no, status, error_code))


async def _retrying[T](step: Callable[[int], Awaitable[T]]) -> T:
    """Run `step(attempt)` up to ATTEMPTS times while it raises TransientError."""
    for attempt in range(1, stages.ATTEMPTS + 1):
        try:
            return await step(attempt)
        except TransientError:
            if attempt == stages.ATTEMPTS:
                raise
            await DBOS.sleep_async(stages.RETRY_BASE_S * 2 ** (attempt - 1))
    raise AssertionError("unreachable")


# (page_no, error code, transient): a transient failure is reprocessable as is.
Failure = tuple[int, str, bool]


@DBOS.workflow(name="acquire_batch")
async def acquire_batch(file_id: UUID, run_no: int, start: int, end: int) -> list[Failure]:
    """Pages start..end of one file; returns the pages that failed. The parser fails a whole
    request for one bad page (422, or 503 timeout for a page that hits its deadline), so after
    a PermanentError or parser_timeout every missing page gets one attempt alone and only the
    bad page fails. Other transient codes (parser_overloaded, ocr_unavailable, ...) mean the
    service is down, not the page: the missing pages fail with that code, without splitting."""
    code, transient, split = "page_failed", False, False
    try:
        await _retrying(lambda a: acquire_step(file_id, run_no, start, end, a))
    except stages.PageRejected as e:  # the OCR refused some pages; the others are stored
        code = e.code
    except PermanentError as e:
        code, split = e.code, True
    except TransientError as e:
        code, transient, split = e.code, True, e.code == "parser_timeout"
    alone: dict[int, tuple[str, bool]] = {}
    if split and start < end:
        for p in await _retrying(lambda _: missing_step(file_id, start, end)):
            try:
                await acquire_step(file_id, run_no, p, p, 1)
            except PermanentError as e:
                alone[p] = (e.code, False)
            except TransientError as e:
                alone[p] = (e.code, True)
    left = await _retrying(lambda _: missing_step(file_id, start, end))
    return [(p, *alone.get(p, (code, transient))) for p in left]


async def _finish(file_id: UUID, run_no: int, status: str, error_code: str | None) -> None:
    await _retrying(lambda _: finish_step(file_id, run_no, status, error_code))


# --- documents (Task 18) -----------------------------------------------------------------------


@DBOS.step(name="prepare")
async def prepare_step(file_id: UUID, run_no: int, attempt: int) -> None:
    await _coded(document.prepare(file_id, run_no, attempt))


@DBOS.workflow(name="prepare_documents")
async def prepare_documents(file_id: UUID, run_no: int) -> str | None:
    """Queue `llm`: segment the pages, or read the sheets. Returns an error code or None."""
    try:
        await _retrying(lambda a: prepare_step(file_id, run_no, a))
    except (PermanentError, TransientError) as e:
        return e.code
    return None


@DBOS.step(name="extract")
async def extract_step(document_id: UUID, run_no: int, attempt: int) -> UUID:
    return await _coded(document.extract(document_id, run_no, attempt))


@DBOS.step(name="verify")
async def verify_step(document_id: UUID, run_no: int, run_id: UUID, attempt: int) -> UUID | None:
    return await _coded(document.verify(document_id, run_no, run_id, attempt))


@DBOS.step(name="analyse")
async def analyse_step(
    document_id: UUID, run_no: int, run_id: UUID, verify_id: UUID | None, attempt: int
) -> UUID | None:
    return await _coded(document.analyse(document_id, run_no, run_id, verify_id, attempt))


@DBOS.step(name="validate")
async def validate_step(document_id: UUID, run_no: int, attempt: int) -> UUID | None:
    return await _coded(document.validate(document_id, run_no, attempt))


@DBOS.step(name="index")
async def index_step(document_id: UUID, run_no: int, invoice_id: UUID, attempt: int) -> None:
    await _coded(document.index(document_id, run_no, invoice_id, attempt))


@DBOS.step(name="finish_document")
async def finish_document_step(
    document_id: UUID, run_no: int, status: str, code: str | None, empty: str | None
) -> None:
    if empty is not None:  # contracts §9: a failed extraction still gets an (empty) invoice
        await _coded(document.persist_empty(document_id, run_no, empty))
    await _coded(document.finish_document(document_id, run_no, status, code))


@DBOS.step(name="pending")
async def pending_step(file_id: UUID, run_no: int) -> list[UUID]:
    return await _coded(document.pending(file_id, run_no))


@DBOS.step(name="outcomes")
async def outcomes_step(file_id: UUID) -> list[tuple[str, str | None]]:
    return await _coded(document.outcomes(file_id))


async def _coded[T](work: Awaitable[T]) -> T:
    """Step errors are stored by DBOS: let only coded errors out, never a message that could
    quote document text."""
    try:
        return await work
    except (PermanentError, TransientError, StaleRun):
        raise
    except Exception as e:
        log.error("step failed", extra={"error": type(e).__name__})
        raise PermanentError("internal_error") from None


@DBOS.workflow(name="process_document")
async def process_document(document_id: UUID, run_no: int) -> None:
    """Workflow doc:{document_id}:{run_no} on queue `llm` (module docstring). Never raises: the
    document ends `completed` or `failed` with a code."""
    stage = "extract"
    try:
        run_id = await _retrying(lambda a: extract_step(document_id, run_no, a))
        stage = "analyse"
        verify_id = await _retrying(lambda a: verify_step(document_id, run_no, run_id, a))
        invoice_id = await _retrying(
            lambda a: analyse_step(document_id, run_no, run_id, verify_id, a)
        )
        if invoice_id is not None:
            await _retrying(lambda a: validate_step(document_id, run_no, a))
            await _retrying(lambda a: index_step(document_id, run_no, invoice_id, a))
        status, code = "completed", None
    except StaleRun:
        log.info("stale run stopped", extra={"document_id": str(document_id), "run_no": run_no})
        return
    except (PermanentError, TransientError) as e:
        status, code = "failed", e.code
    empty = None
    if status == "failed" and stage == "extract":
        empty = "extraction_refused" if code == "llm_refused" else "extraction_failed"
    try:
        await _retrying(lambda _: finish_document_step(document_id, run_no, status, code, empty))
    except StaleRun:
        return
    except (PermanentError, TransientError) as e:  # nothing left to record it with
        log.error("document not finished", extra={"document_id": str(document_id), "error": e.code})


async def _llm_queue() -> Any:
    queue = await DBOS.retrieve_queue_async(LLM)
    if queue is None:
        raise RuntimeError("queue llm is not registered")
    return queue


async def after_acquire(file_id: UUID, run_no: int) -> str | None:
    """Segmentation (or the sheets) as one `llm` workflow, then one `process_document` per
    pending document, all awaited. Returns prepare's error code, if it failed."""
    queue = await _llm_queue()
    with SetWorkflowID(f"prep:{file_id}:{run_no}"):
        prep = await queue.enqueue_async(prepare_documents, file_id, run_no)
    code: str | None = await prep.get_result()
    if code is not None:
        return code
    handles = []
    for doc_id in await _retrying(lambda _: pending_step(file_id, run_no)):
        with SetWorkflowID(f"doc:{doc_id}:{run_no}"):
            handles.append(await queue.enqueue_async(process_document, doc_id, run_no))
    for h in handles:
        await h.get_result()
    return None


@DBOS.workflow(name="file_documents")
async def file_documents(file_id: UUID, run_no: int, pages: int, failed: list[Failure]) -> None:
    """Workflow docs:{file_id}:{run_no}, started by process_file after acquisition: after_acquire,
    then the file's final status (document.file_status)."""
    try:
        prep_error = await after_acquire(file_id, run_no)
        docs = await _retrying(lambda _: outcomes_step(file_id))
        status, code = document.file_status(pages=pages, failed=failed, docs=docs)
        if prep_error is not None and status != "failed":
            status, code = "failed", prep_error  # no documents to show for the pages
        await _finish(file_id, run_no, status, code)
    except StaleRun:
        log.info("stale run stopped", extra={"file_id": str(file_id), "run_no": run_no})
    except Exception as e:  # a bug: do not leave the file `processing` forever
        log.error(
            "file_documents failed", extra={"file_id": str(file_id), "error": type(e).__name__}
        )
        await _finish(file_id, run_no, "failed", "internal_error")
        raise


@DBOS.workflow(name="process_file")
async def process_file(file_id: UUID, run_no: int) -> None:
    """Workflow `file:{file_id}:{run_no}`: inspect, acquire (one `acquire_batch` per 8 pages
    on queue `ocr`), then hands over to `file_documents` (documents on queue `llm`, the final
    status: one bad page or document makes the file completed_with_errors; it fails only when
    every page or every document failed)."""
    try:
        try:
            pages = await _retrying(lambda a: inspect_step(file_id, run_no, a))
        except PermanentError as e:  # the file is bad, unless the fault is ours
            status = "failed" if e.code in OUR_FAULTS else "rejected"
            await _finish(file_id, run_no, status, e.code)
            return
        except TransientError as e:
            await _finish(file_id, run_no, "failed", e.code)
            return
        queue = await DBOS.retrieve_queue_async(OCR)
        if queue is None:
            raise RuntimeError("queue ocr is not registered")
        failed: list[Failure] = []
        for start in range(1, pages + 1, BATCH):
            end = min(start + BATCH - 1, pages)
            handle = await queue.enqueue_async(acquire_batch, file_id, run_no, start, end)
            failed += await handle.get_result()
        # The LLM part runs in its own, unqueued workflow: this one ends here and frees its
        # files / large_files slot (the parser is done with the file) for the next upload.
        with SetWorkflowID(f"docs:{file_id}:{run_no}"):
            await DBOS.start_workflow_async(file_documents, file_id, run_no, pages, failed)
    except StaleRun:
        log.info("stale run stopped", extra={"file_id": str(file_id), "run_no": run_no})
    except Exception as e:  # a bug: do not leave the file `processing` forever
        log.error("process_file failed", extra={"file_id": str(file_id), "error": type(e).__name__})
        await _finish(file_id, run_no, "failed", "internal_error")
        raise


def register_queues() -> None:
    s = get_settings()
    DBOS.register_queue(FILES, global_concurrency=4)
    DBOS.register_queue(LARGE_FILES, global_concurrency=2)
    DBOS.register_queue(OCR, global_concurrency=4)
    # Workflows only: calls are paced by the worker's LLM gate (limits.py, LLM_RPM per call).
    DBOS.register_queue(LLM, global_concurrency=s.LLM_CONCURRENCY)
    search_requests.register()


def launch() -> None:
    """Start DBOS in this process (recovers this executor's pending workflows) and register the
    queues, which DBOS 3.7 only accepts after launch. The system tables come from
    `dbos migrate` run as the owner; the app role never migrates."""
    DBOS(
        config={
            "name": "docintel",
            "system_database_url": system_db_url(),
            "application_version": APP_VERSION,
            "run_migrations": False,
            "log_level": "WARNING",
        }
    )
    DBOS.launch()
    register_queues()


async def _enqueue_uploaded() -> None:
    try:
        await runtime.publish_worker_settings()
        for file_id, run_no, size in await stages.uploaded_files():
            await enqueue_file(file_id, run_no, size)
    finally:
        await get_sessionmaker().kw["bind"].dispose()  # its connections belong to this loop


# --- supervision (fm F2-F4) ---------------------------------------------------------------------

SUPERVISE_S = 30.0
GRACE_S = 120  # a file row younger than this may not have its workflow visible yet


ORPHAN_PASSES = 3  # a workflow seen orphaned this many passes in a row restarts the worker
_reported_old: set[str] = set()  # older-version workflows already logged (ids, once each)


def _version() -> str:
    from dbos._utils import GlobalParams

    return GlobalParams.app_version


async def _workflow_live(workflow_ids: list[str]) -> bool:
    """A PENDING or ENQUEUED workflow of THIS application version: DBOS recovery resumes only
    the current version, so an older one is as dead as none (fix round 2)."""
    found = await DBOS.list_workflows_async(
        workflow_ids=workflow_ids,
        status=["PENDING", "ENQUEUED"],
        app_version=_version(),
        load_input=False,
        load_output=False,
    )
    return bool(found)


async def supervise(suspects: dict[str, int]) -> dict[str, int]:
    """One supervision pass (F2-F4); returns how many passes in a row each orphan was seen.

    - Files still `uploaded` after GRACE_S are enqueued (F3: a lost enqueue; the workflow ID is
      fixed, so a file already running is not started twice).
    - Files `processing` after GRACE_S with no PENDING or ENQUEUED workflow of this application
      version for their run are marked failed / `interrupted` (F4), so they can be reprocessed
      or erased. A workflow of an older version is never resumed (DBOS recovers only the
      current version), so it counts as dead; it is logged once, by id, and left alone.
    - This executor's PENDING workflows of this version that are not running in this process
      (a workflow body that died on a database error), seen in ORPHAN_PASSES passes in a row:
      SystemExit(3) (F2). The restart runs DBOS recovery, which resumes them.
    Raises TransientError("db_unavailable") while the database is down (the caller keeps going).
    """
    for file_id, run_no, size in await stages.stale_files("uploaded", GRACE_S):
        await enqueue_file(file_id, run_no, size)
    for file_id, run_no, _ in await stages.stale_files("processing", GRACE_S):
        if not await _workflow_live([f"file:{file_id}:{run_no}", f"docs:{file_id}:{run_no}"]):
            log.warning("interrupted file", extra={"file_id": str(file_id), "run_no": run_no})
            await stages.interrupt(file_id, run_no)
    from dbos._dbos import _get_dbos_instance
    from dbos._utils import GlobalParams

    pending = await DBOS.list_workflows_async(
        status="PENDING",
        executor_id=GlobalParams.executor_id,
        load_input=False,
        load_output=False,
    )
    current = {w.workflow_id for w in pending if w.app_version == _version()}
    for wid in sorted({w.workflow_id for w in pending} - current - _reported_old):
        _reported_old.add(wid)
        log.warning("workflow of an older application version left alone", extra={"wf": wid})
    active = set(_get_dbos_instance()._active_workflows_set.activeList())
    seen = {wid: suspects.get(wid, 0) + 1 for wid in current - active}
    if any(n >= ORPHAN_PASSES for n in seen.values()):
        log.error("orphaned workflows: restarting for recovery", extra={"count": len(seen)})
        raise SystemExit(3)
    return seen


def _supervise_forever() -> None:
    suspects: dict[str, int] = {}
    while True:
        threading.Event().wait(SUPERVISE_S)
        try:
            suspects = asyncio.run(_supervised(suspects))
        except (TransientError, PermanentError) as e:  # database down: try again next tick
            log.warning("supervision skipped", extra={"error": e.code})
        except Exception as e:
            mapped = stages.as_transient(e)
            if mapped is None:
                raise
            log.warning("supervision skipped", extra={"error": mapped.code})


async def _supervised(suspects: dict[str, int]) -> dict[str, int]:
    try:
        return await supervise(suspects)
    finally:
        await get_sessionmaker().kw["bind"].dispose()  # its connections belong to this loop


def main() -> None:
    configure_logging()
    s = get_settings()
    if s.GROUNDING_MODE == "off" and not s.EVAL_MODE:  # contracts §5, as the api refuses
        raise RuntimeError("GROUNDING_MODE=off is an evaluation ablation; set EVAL_MODE=true")
    launch()
    asyncio.run(_enqueue_uploaded())
    log.info("worker started")
    _supervise_forever()  # SystemExit(3) when a workflow needs recovery: compose restarts us


if __name__ == "__main__":
    main()
