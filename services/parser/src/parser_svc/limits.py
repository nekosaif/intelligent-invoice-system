import errno
import json
import os
import resource
import sys
from dataclasses import dataclass


class Reject(Exception):
    """Maps 1:1 to the 422 `reason` values in the parser contract; `extra` adds fields to the body (max_rows)."""

    def __init__(self, reason: str, extra: dict | None = None):
        super().__init__(reason)
        self.reason, self.extra = reason, extra or {}


class Unavailable(Exception):
    """Transient: 503 {reason: busy|timeout}. The caller retries with backoff."""

    def __init__(self, reason: str = "busy"):
        super().__init__(reason)
        self.reason = reason


EXIT_BUSY = 75  # EX_TEMPFAIL: the shared scratch tmpfs is full


def own_limit(e: BaseException) -> bool:
    """The child hit its own RLIMIT_AS / RLIMIT_FSIZE: a property of the file (ruling R30) -> 422."""
    return isinstance(e, MemoryError) or (isinstance(e, OSError) and e.errno in (errno.ENOMEM, errno.EFBIG))


def shared_full(e: BaseException) -> bool:
    """The shared tmpfs is full: load, not the file -> 503 busy."""
    return isinstance(e, OSError) and e.errno in (errno.ENOSPC, errno.EDQUOT)


def as_reject(e: BaseException) -> BaseException:
    """For `except Exception as e: raise as_reject(e) from None` around third-party parsing: resource errors
    pass through to child_main, anything else is corrupt. (PIL raises OSError for bad images too, so decide
    by errno, never by class.)"""
    return e if own_limit(e) or shared_full(e) else Reject("corrupt")


@dataclass(frozen=True)
class Limits:
    max_file_bytes: int
    max_pdf_pages: int
    max_image_pixels: int
    max_workbook_bytes: int
    max_workbook_cells: int  # enforced from sheet dimensions before rows are read
    max_csv_bytes: int
    cache_bytes: int  # completed blobs kept; leaves tmpfs headroom for in-flight uploads and scratch
    tmpfs_bytes: int  # budget within the tmpfs (compose: size=2g; the rest is page/sheet scratch headroom)
    parse_timeout_s: float
    page_timeout_s: float = 60.0  # page rendering deadline; < parse_timeout_s < gunicorn -t
    sheet_timeout_s: float = 60.0  # per rows request; < gunicorn -t (sheet metadata uses parse_timeout_s)
    child_mem_bytes: int = 1536 * 1024 * 1024  # RLIMIT_AS of every parse child
    child_fsize_bytes: int = 64 * 1024 * 1024  # RLIMIT_FSIZE of every parse child (PNG, rows.json)
    max_children: int = 2  # concurrent parse children per worker process
    child_wait_s: float = 10.0  # wait for a child slot, then 503 busy

    @classmethod
    def from_env(cls) -> "Limits":
        e = lambda k, d: int(os.environ.get(k, d))  # noqa: E731
        mb = 1024 * 1024
        return cls(
            max_file_bytes=e("MAX_FILE_MB", 500) * mb,
            max_pdf_pages=e("MAX_PDF_PAGES", 2000),
            max_image_pixels=e("MAX_IMAGE_MP", 100) * 1_000_000,
            max_workbook_bytes=e("MAX_WORKBOOK_MB", 1024) * mb,
            max_workbook_cells=e("MAX_WORKBOOK_CELLS", 2_000_000),
            max_csv_bytes=e("MAX_CSV_MB", 200) * mb,
            cache_bytes=e("CACHE_MB", 1024) * mb,
            tmpfs_bytes=e("TMPFS_MB", 1536) * mb,
            parse_timeout_s=float(os.environ.get("PARSE_TIMEOUT_S", 120)),
            page_timeout_s=float(os.environ.get("PAGE_TIMEOUT_S", 60)),
            sheet_timeout_s=float(os.environ.get("SHEET_TIMEOUT_S", 60)),
            child_mem_bytes=e("CHILD_MEM_MB", 1536) * mb,
            child_fsize_bytes=e("CHILD_FSIZE_MB", 64) * mb,
        )


def child_main(work, over_limit: str = "too_large") -> None:
    """Entry point of every parse child. Caps memory and file size before anything else, runs
    work(limits) -> dict and prints one JSON line (contracts §3 child outcome mapping, ruling R30):
    Reject -> {"reject": reason}; own RLIMIT_AS/RLIMIT_FSIZE hit -> {"reject": over_limit} (too_large, or
    bad_range for a rows request); shared tmpfs full -> exit EXIT_BUSY (503 busy); anything else, including
    BaseExceptions such as a Rust panic -> corrupt. No traceback is printed."""
    limits = Limits.from_env()
    resource.setrlimit(resource.RLIMIT_AS, (limits.child_mem_bytes, limits.child_mem_bytes))
    resource.setrlimit(resource.RLIMIT_FSIZE, (limits.child_fsize_bytes, limits.child_fsize_bytes))
    try:
        out = work(limits)
    except Reject as r:
        out = {"reject": r.reason, **r.extra}
    except (SystemExit, KeyboardInterrupt):
        raise
    except BaseException as e:
        if shared_full(e):
            sys.exit(EXIT_BUSY)
        out = {"reject": over_limit if own_limit(e) else "corrupt"}
    print(json.dumps(out))
