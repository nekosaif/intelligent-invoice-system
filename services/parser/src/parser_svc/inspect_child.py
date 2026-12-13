"""Runs in a throwaway child process: every call into pdfium, Pillow and zipfile on
untrusted bytes happens here so the parent can kill it on a deadline or survive a segfault.

Usage: python -m parser_svc.inspect_child <path> <scratchdir> ; prints one JSON line.
"""
import sys
from pathlib import Path

from PIL import Image

from . import image, pdf, sheet
from .limits import Limits, Reject, as_reject, child_main
from .sniff import IMAGE_FORMATS, sniff


def _pdf_pages(path: Path, limits: Limits, flags: list[str]) -> int:
    doc = pdf.open_pdf(path)
    try:
        n = len(doc)
        if pdf.permissions_encrypted(doc):
            flags.append("permissions_encrypted")
    finally:
        doc.close()
    if n > limits.max_pdf_pages:
        raise Reject("too_many_pages")
    return n


def _image_pages(path: Path, limits: Limits) -> int:
    try:
        with Image.open(path, formats=IMAGE_FORMATS) as im:  # header only, nothing decoded yet
            if im.width * im.height > limits.max_image_pixels:
                raise Reject("pixel_bomb")
            im.verify()
        with Image.open(path, formats=IMAGE_FORMATS) as im:
            return image.page_count(im, limits)  # per-frame size of a multi-page TIFF is checked when rendered
    except Image.DecompressionBombError:
        raise Reject("pixel_bomb") from None
    except Reject:
        raise
    except Exception as e:
        raise as_reject(e) from None


def inspect(path: Path, limits: Limits, scratch: Path) -> dict:
    Image.MAX_IMAGE_PIXELS = limits.max_image_pixels
    with open(path, "rb") as f:
        head = f.read(8192)
    kind = sniff(head, path, limits)
    if kind == "csv" and path.stat().st_size > limits.max_csv_bytes:
        raise Reject("too_large")
    flags: list[str] = []
    pages = _pdf_pages(path, limits, flags) if kind == "pdf" else _image_pages(path, limits) if kind == "image" else None
    # workbook-wide 2M-cell limit: too_large before the blob is cached; the core needs no GET /sheet
    meta = sheet.meta(path, kind, limits, scratch) if kind in ("xlsx", "xls", "csv") else None
    return {"kind": kind, "pages": pages, "sheets": len(meta) if meta is not None else None, "sheets_meta": meta,
            "flags": flags}


if __name__ == "__main__":
    child_main(lambda limits: inspect(Path(sys.argv[1]), limits, Path(sys.argv[2])))
