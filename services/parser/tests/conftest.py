import io
import zipfile

import pypdfium2 as pdfium
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfReader, PdfWriter

from parser_svc.app import create_app
from parser_svc.limits import Limits


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Limits.from_env(), tmp_path / "blobs")) as c:
        yield c


def _png(size=(8, 8)) -> bytes:
    b = io.BytesIO()
    Image.new("RGB", size, "white").save(b, "PNG")
    return b.getvalue()


def _pdf(pages: int) -> bytes:
    pdf = pdfium.PdfDocument.new()
    for _ in range(pages):
        pdf.new_page(100, 100)
    b = io.BytesIO()
    pdf.save(b)
    return b.getvalue()


def _encrypted_pdf() -> bytes:
    w = PdfWriter()
    w.add_blank_page(100, 100)
    w.encrypt("secret")
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def _zip(entries: dict[str, bytes], declared_size: int | None = None) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in entries.items():
            z.writestr(name, data)
        if declared_size:  # lie in the central directory: no real gigabytes are written
            z.filelist[-1].file_size = declared_size
    return b.getvalue()


def _png_declaring(w: int, h: int) -> bytes:
    """Real PNG header chunk with huge dimensions and no pixel data."""
    data = bytearray(_png())
    data[16:24] = w.to_bytes(4, "big") + h.to_bytes(4, "big")
    import zlib

    data[29:33] = zlib.crc32(bytes(data[12:29])).to_bytes(4, "big")
    return bytes(data)


FIXTURES = {
    "png": _png,
    "pdf": lambda: _pdf(2),
    "encrypted_pdf": _encrypted_pdf,
    "xlsx": lambda: _zip({"xl/workbook.xml": b"<workbook/>"}),
    "xlsx_with_1gb_zero_entry": lambda: _zip({"xl/workbook.xml": b"<workbook/>", "xl/big.bin": b"0"}, 2**30 + 1),
    "xlsm_with_vba": lambda: _zip({"xl/workbook.xml": b"<workbook/>", "xl/vbaProject.bin": b"x"}),
    "docx": lambda: _zip({"word/document.xml": b"<d/>"}),
    "pdf_2001_blank_pages": lambda: _pdf(2001),
    "png_declaring_20000x20000": lambda: _png_declaring(20000, 20000),
    "csv": lambda: b"a,b\n1,2\n",
}


@pytest.fixture
def make():
    return lambda name: FIXTURES[name]()


def _real_xlsx() -> bytes:
    import openpyxl

    wb, b = openpyxl.Workbook(), io.BytesIO()
    wb.active.append(["a", 1])
    wb.save(b)
    return b.getvalue()


def _real_xlsm() -> bytes:
    """openpyxl xlsx rewritten the way Excel writes .xlsm: macroEnabled content type + vbaProject.bin."""
    src, out = zipfile.ZipFile(io.BytesIO(_real_xlsx())), io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for i in src.infolist():
            data = src.read(i.filename)
            if i.filename == "[Content_Types].xml":
                data = data.replace(b"spreadsheetml.sheet.main+xml", b"ms-excel.sheet.macroEnabled.main+xml")
                data = data.replace(b"</Types>", b'<Default Extension="bin" ContentType="application/vnd.ms-office.vbaProject"/></Types>')
            z.writestr(i, data)
        z.writestr("xl/vbaProject.bin", b"\xd0\xcf\x11\xe0 fake vba")
    return out.getvalue()


FIXTURES["real_xlsx"] = _real_xlsx
FIXTURES["real_xlsm"] = _real_xlsm
