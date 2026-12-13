import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont

from ocr_svc.app import create_app
from ocr_svc.engines import RapidOcrEngine, Settings


def draw_text(text: str, size: int = 48) -> Image.Image:
    font = ImageFont.load_default(size=size)  # bundled with Pillow, no system font needed
    img = Image.new("RGB", (int(size * len(text) * 0.7) + 80, size * 2 + 40), "white")
    ImageDraw.Draw(img).text((40, 40), text, fill="black", font=font)
    return img


def png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def ocr(client, img: Image.Image) -> dict:
    r = client.post("/ocr", content=png(img), headers={"content-type": "image/png"})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture(scope="session")
def rapid():
    return RapidOcrEngine()  # one model load for the whole run


@pytest.fixture(scope="session")
def client(rapid):
    return TestClient(create_app(Settings(OCR_ENGINE="rapidocr"), fallback=rapid))


@pytest.fixture(scope="session")
def vl_client(rapid):
    import os

    url = os.environ.get("VLLM_OCR_URL", "http://localhost:8118/v1")
    return TestClient(create_app(Settings(OCR_ENGINE="paddleocr_vl", VLLM_OCR_URL=url), fallback=rapid))


@pytest.fixture
def sample_invoice_png() -> Image.Image:
    img = Image.new("RGB", (1400, 900), "white")
    d = ImageDraw.Draw(img)
    f = ImageFont.load_default(size=36)
    d.text((60, 40), "INVOICE INV-2042   Acme Supplies Ltd", fill="black", font=f)
    d.text((60, 110), "Date 2026-11-30   Due 2026-12-30", fill="black", font=f)
    for i, row in enumerate([("Item", "Qty", "Price", "Amount"), ("Widget A", "2", "10.00", "20.00"),
                             ("Widget B", "5", "4.50", "22.50"), ("Cable", "1", "7.25", "7.25"),
                             ("Subtotal", "", "", "49.75"), ("Tax 10%", "", "", "4.98"), ("TOTAL", "", "", "54.73")]):
        y = 220 + i * 70
        d.line([(50, y - 8), (1350, y - 8)], fill="black", width=2)
        for x, cell in zip((70, 600, 800, 1100), row):
            d.text((x, y), cell, fill="black", font=f)
    return img
