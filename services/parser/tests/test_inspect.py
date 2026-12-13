import hashlib

import pytest

from parser_svc.cache import Cache
from parser_svc.limits import Limits


def test_kind_comes_from_content_not_name(client, make):
    r = client.post("/blobs", content=make("png"), headers={"x-declared-name": "invoice.pdf"}).json()
    assert r["kind"] == "image" and "extension_mismatch" in r["flags"] and r["pages"] == 1


@pytest.mark.parametrize(
    "name,kind,pages",
    [("pdf", "pdf", 2), ("real_xlsx", "xlsx", None), ("csv", "csv", None)],
)
def test_accepts_supported_kinds(client, make, name, kind, pages):
    payload = make(name)
    r = client.post("/blobs", content=payload).json()
    assert (r["kind"], r["pages"], r["flags"]) == (kind, pages, [])
    assert r["sha256"] == hashlib.sha256(payload).hexdigest() and r["size"] == len(payload)
    assert client.get("/blobs/" + r["sha256"]).status_code == 200


@pytest.mark.parametrize(
    "payload,reason",
    [
        (b"", "empty"),
        (b"%PDF-1.7\n" + b"\x00" * 64, "corrupt"),
        ("encrypted_pdf", "encrypted"),
        ("xlsx_with_1gb_zero_entry", "zip_bomb"),
        ("xlsm_with_vba", "macro_enabled"),
        ("docx", "unsupported_type"),
        ("pdf_2001_blank_pages", "too_many_pages"),
        ("png_declaring_20000x20000", "pixel_bomb"),
        (b"MZ\x90\x00" + b"\x00" * 64, "unsupported_type"),
    ],
)
def test_rejections(client, make, payload, reason):
    r = client.post("/blobs", content=make(payload) if isinstance(payload, str) else payload)
    assert r.status_code == 422 and r.json()["reason"] == reason


def test_rejected_blob_is_not_cached(client, make):
    payload = make("xlsm_with_vba")
    client.post("/blobs", content=payload)
    assert client.get("/blobs/" + hashlib.sha256(payload).hexdigest()).status_code == 404


def test_too_large_is_enforced_while_streaming(tmp_path, make):
    from fastapi.testclient import TestClient

    from parser_svc.app import create_app

    lim = Limits.from_env()
    small = Limits(**{**lim.__dict__, "max_file_bytes": 10})
    with TestClient(create_app(small, tmp_path)) as c:
        r = c.post("/blobs", content=make("png"))
    assert r.status_code == 422 and r.json()["reason"] == "too_large"
    assert not list(tmp_path.iterdir())  # partial upload cleaned up


def test_evicted_blob_is_404(client):
    assert client.get("/blobs/" + "0" * 64).status_code == 404


def test_malformed_sha_is_404_not_path_traversal(client):
    assert client.get("/blobs/..%2F..%2Fetc%2Fpasswd").status_code == 404


def test_cache_evicts_least_recently_used(tmp_path):
    c = Cache(tmp_path, cap_bytes=25)
    shas = [f"{i:x}" * 64 for i in range(3)]
    for i, sha in enumerate(shas[:2]):
        t = c.tmp_path()
        t.write_bytes(b"x" * 10)
        c.put(t, sha)
        import os

        os.utime(c.path(sha), (i, i))  # deterministic ordering: shas[0] oldest
    assert c.get(shas[0])  # touching it makes shas[1] the LRU
    t = c.tmp_path()
    t.write_bytes(b"x" * 10)
    c.put(t, shas[2])
    assert c.get(shas[1]) is None and c.get(shas[0]) and c.get(shas[2])
