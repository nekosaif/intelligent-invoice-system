import errno
import hashlib
import io
import os
import sys
import time

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from parser_svc import app as app_mod
from parser_svc.cache import Busy, Cache
from parser_svc.limits import Limits


def _client(tmp_path, **over):
    lim = Limits(**{**Limits.from_env().__dict__, **over})
    return TestClient(app_mod.create_app(lim, tmp_path))


def test_real_excel_workbooks_are_decided_by_structure(client, make):
    assert client.post("/blobs", content=make("real_xlsx")).json()["kind"] == "xlsx"
    r = client.post("/blobs", content=make("real_xlsm"))
    assert r.status_code == 422 and r.json()["reason"] == "macro_enabled"


def test_xlsm_mime_is_what_libmagic_reports(make):
    """Guards the premise: libmagic gives a non-zip MIME for a realistic .xlsm."""
    import magic

    assert magic.from_buffer(make("real_xlsm")[:8192], mime=True) != "application/zip"


@pytest.mark.parametrize(
    "child,status,reason",
    [  # contracts §3 child outcome mapping (R30): deadline 503 timeout, crash signal 422 corrupt, garbage 503
        ([sys.executable, "-c", "import time; time.sleep(60)"], 503, "timeout"),  # hang / spin in a native parser
        ([sys.executable, "-c", "import os; os.abort()"], 422, "corrupt"),  # segfault-like crash
        ([sys.executable, "-c", "print('not json')"], 503, "busy"),
    ],
    ids=["hang", "crash", "garbage"],
)
def test_child_hang_crash_garbage_mapping_and_server_survives(tmp_path, make, monkeypatch, child, status, reason):
    monkeypatch.setattr(app_mod, "CHILD_CMD", child)
    with _client(tmp_path, parse_timeout_s=1.0) as c:
        t0 = time.monotonic()
        r = c.post("/blobs", content=make("pdf"))
        assert time.monotonic() - t0 < 1.0 + 3.0
        assert r.status_code == status and r.json()["reason"] == reason
        assert c.get("/healthz").status_code == 200
    assert not list(tmp_path.iterdir())


def test_timed_out_child_is_killed(tmp_path, make, monkeypatch):
    marker = tmp_path / "pid"
    code = f"import os,time; open({str(marker)!r},'w').write(str(os.getpid())); time.sleep(60)"
    monkeypatch.setattr(app_mod, "CHILD_CMD", [sys.executable, "-c", code])
    with _client(tmp_path / "c", parse_timeout_s=1.0) as c:
        c.post("/blobs", content=make("pdf"))
    pid = int(marker.read_text())
    time.sleep(0.2)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def _put(c: Cache, n: int, name: str) -> str:
    sha = hashlib.sha256(name.encode()).hexdigest()
    t = c.tmp_path()
    t.write_bytes(b"x" * n)
    c.put(t, sha)
    return sha


def test_eviction_before_write_keeps_total_under_cap(tmp_path):
    c = Cache(tmp_path, cap_bytes=30, tmpfs_bytes=40)
    old = [_put(c, 10, f"b{i}") for i in range(3)]
    for i, s in enumerate(old):
        os.utime(c.path(s), (i, i))
    c.make_room(15)  # an incoming 15-byte upload must fit before it is written
    left = sum(p.stat().st_size for p in tmp_path.iterdir())
    assert left + 15 <= 30
    assert c.get(old[0]) is None and c.get(old[2])  # LRU went first


def test_inflight_temp_counts_against_tmpfs(tmp_path):
    c = Cache(tmp_path, cap_bytes=30, tmpfs_bytes=30)
    _put(c, 10, "a")
    c.tmp_path().write_bytes(b"y" * 15)  # another worker's upload in flight
    with pytest.raises(Busy):
        c.make_room(20)


def test_stale_tmp_file_is_swept_fresh_one_kept(tmp_path):
    c = Cache(tmp_path, cap_bytes=100, stale_s=60)
    stale, fresh = c.tmp_path(), c.tmp_path()
    stale.write_bytes(b"x"), fresh.write_bytes(b"x")
    os.utime(stale, (time.time() - 3600,) * 2)
    c.make_room(1)
    assert not stale.exists() and fresh.exists()


def test_enospc_during_upload_is_503_without_partial_file(tmp_path, make, monkeypatch):
    class Full:
        def __init__(self, f): self.f = f
        def write(self, b): raise OSError(errno.ENOSPC, "No space left on device")
        def __enter__(self): return self
        def __exit__(self, *a): self.f.close()

    real_open = open
    monkeypatch.setattr(app_mod, "open", lambda p, m="r", *a: Full(real_open(p, m)), raising=False)
    with _client(tmp_path) as c:
        r = c.post("/blobs", content=make("png"))
    assert r.status_code == 503 and r.json()["reason"] == "busy"
    assert not list(tmp_path.iterdir())


def test_full_cache_evicts_instead_of_failing(tmp_path, make):
    one = len(make("png"))
    cap = one * 2 + 1
    with _client(tmp_path, cache_bytes=cap, tmpfs_bytes=cap + one) as c:
        for k in (8, 9, 10):  # three distinct PNGs of ~equal size into a cache that holds two
            b = io.BytesIO()
            Image.new("RGB", (k, k), "white").save(b, "PNG")
            assert c.post("/blobs", content=b.getvalue()).status_code == 200
    assert sum(p.stat().st_size for p in tmp_path.iterdir()) <= cap
