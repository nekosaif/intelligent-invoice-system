"""Decide what a blob is from its bytes. The client's name and MIME type are never consulted."""
import codecs
import zipfile
from pathlib import Path
from typing import Literal

import magic

from .limits import Limits, Reject

Kind = Literal["pdf", "image", "xlsx", "xls", "csv"]

IMAGE_FORMATS = ["PNG", "JPEG", "TIFF", "WEBP", "GIF", "BMP"]  # explicit list keeps EPS (Ghostscript) out
_IMAGE_MIMES = {"image/png", "image/jpeg", "image/tiff", "image/webp", "image/gif", "image/bmp", "image/x-ms-bmp"}


def _zip_family(mime: str, head: bytes) -> bool:
    # libmagic reports many MIMEs for OOXML (e.g. ...macroEnabled.12 for .xlsm): never trust the
    # string, treat anything zip-shaped as a candidate and decide by structure.
    return (head[:4] == b"PK\x03\x04" or mime == "application/zip"
            or mime.startswith(("application/vnd.openxmlformats-", "application/vnd.ms-excel.sheet")))


_XLS_MIMES = {"application/vnd.ms-excel", "application/x-ole-storage", "application/CDFV2"}


def sniff(head: bytes, path: Path, limits: Limits | None = None) -> Kind:
    limits = limits or Limits.from_env()
    mime = magic.from_buffer(head, mime=True)
    if mime == "application/pdf":
        return "pdf"
    if mime in _IMAGE_MIMES:
        return "image"
    if mime in _XLS_MIMES:
        return "xls"
    if _zip_family(mime, head):
        _check_workbook_zip(path, limits)
        return "xlsx"
    if mime.startswith("text/") and (b"\x00" not in head or head[:2] in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "csv"  # UTF-16 text has NULs; only with a BOM is it known to be text (sheet._encoding decodes it)
    raise Reject("unsupported_type")


def _check_workbook_zip(path: Path, limits: Limits) -> None:
    try:
        with zipfile.ZipFile(path) as z:  # reads the central directory only
            infos = z.infolist()
    except zipfile.BadZipFile:
        raise Reject("corrupt") from None
    # Declared sizes are checked before anything is extracted. Task 7 must still
    # stream with a hard byte cap because a hostile archive can understate them.
    if sum(i.file_size for i in infos) > limits.max_workbook_bytes:
        raise Reject("zip_bomb")
    names = {i.filename for i in infos}
    if "xl/vbaProject.bin" in names:
        raise Reject("macro_enabled")
    if "xl/workbook.xml" not in names:
        raise Reject("unsupported_type")
