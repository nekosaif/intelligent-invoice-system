"""All HTTP to the running system lives here. Shapes follow docs/design/contracts.md section 1 and
spec section 12 (invoice and history shapes are still assumed); adjust only this file when the API lands."""
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

import httpx

DONE = {"completed", "completed_with_errors", "failed", "rejected"}
NINE = ["invoice_number", "invoice_date", "supplier_name", "customer_name", "subtotal", "tax", "total", "currency"]


def _unwrap(body, *keys):
    """The API may return a bare list or {'items': [...]}; accept both."""
    if isinstance(body, dict):
        for k in keys:
            if k in body:
                return body[k]
    return body


def _val(x):
    return x.get("value") if isinstance(x, dict) and "value" in x else x


def _flat(inv: dict) -> dict:
    """Keeps the whole field_meta (confidence, signals, rejected, notes, evidence), line-item meta and pages, so a run can be
    diagnosed after its files are deleted (diag H1)."""
    doc = inv.get("document") or {}
    return {"id": inv.get("id"), "fields": {f: _val(inv.get(f)) for f in NINE}, "line_items": [{k: _val(v) if k != "meta" else v for k, v in r.items()} for r in inv.get("line_items") or []],
            "meta": inv.get("field_meta") or {}, "issues": inv.get("issues") or [], "needs_review": inv.get("needs_review"), "review_status": inv.get("review_status"),
            "page_from": inv.get("page_from", doc.get("page_from")), "page_to": inv.get("page_to", doc.get("page_to")), "pages": inv.get("pages") or []}


def page_engines(f: dict, invs: list[dict]) -> dict | None:
    """Engine counts over the pages that name one (text-layer pages carry none). None when the API reports no page engine at
    all: today's PageRef is page_no/width/height only, so the reader cannot be verified per page (core change C2)."""
    pages = f.get("pages") or [p for i in invs for p in i.get("pages") or []]
    if not any("engine" in p for p in pages):
        return None
    out: dict = {}
    for p in pages:
        if p.get("engine"):
            out[p["engine"]] = out.get(p["engine"], 0) + 1
    return out


def _pdf_of_images(paths: list[Path], tmp: Path) -> Path:
    from PIL import Image
    ims = [Image.open(p).convert("RGB") for p in paths]
    out = tmp / "pages.pdf"
    ims[0].save(out, save_all=True, append_images=ims[1:])
    return out


def upload_path(sample, tmp: Path) -> Path:
    """The file actually uploaded for a sample. A merged multi-page scan carries PIL's creation time, so its bytes (and
    sha256) are new on every run and can never be a duplicate."""
    return sample.files[0] if len(sample.files) == 1 else _pdf_of_images(sample.files, tmp)


class Api:
    def __init__(self, base_url: str | None = None, email: str | None = None, password: str | None = None, timeout_s: float | None = None):
        # timeout_s: how long wait() waits for one file; default EVAL_FILE_TIMEOUT_S (900 s). A slower model host needs more for
        # the single 96-invoice register PDF (a harness limit, not a pipeline failure).
        timeout_s = timeout_s or float(os.environ.get("EVAL_FILE_TIMEOUT_S", "900"))
        # Trust only the stack's own Caddy root CA (EVAL_CA_BUNDLE, see `make eval-ca`); verification is never turned off.
        origin = (base_url or os.environ.get("EVAL_BASE_URL", "https://localhost:8443")).rstrip("/")
        # Cookie sessions need an Origin on unsafe methods (auth/deps.py check_origin); an API key would not.
        self.http = httpx.Client(base_url=origin + "/api/v1", timeout=60, verify=os.environ.get("EVAL_CA_BUNDLE") or True, headers={"Origin": origin})
        self.email, self.password = email or os.environ.get("EVAL_EMAIL", ""), password or os.environ.get("EVAL_PASSWORD", "")
        self.timeout_s = timeout_s
        self.uploaded: list[str] = []

    def login(self):
        self.http.post("/auth/login", json={"email": self.email, "password": self.password}).raise_for_status()  # session cookie kept by the client

    def _send(self, call) -> httpx.Response:
        """call() sends one request; on 401 (session expiry) log in again and send it once more. Raises on any other error,
        so an HTTP failure stops the run instead of being scored as a pipeline failure (diag H2)."""
        r = call()
        if r.status_code == 401 and self.email:
            self.login()
            r = call()
        return r.raise_for_status()

    def get(self, url: str, **kw) -> dict:
        return self._send(lambda: self.http.get(url, **kw)).json()

    def files(self):
        """Every live file on the stack (GET /files pages of 100)."""
        off = 0
        while True:
            body = self.get("/files", params={"limit": 100, "offset": off})
            items = _unwrap(body, "items")
            yield from items
            off += len(items)
            if len(items) < 100 or (isinstance(body, dict) and off >= body.get("total", off + 1)):
                return

    def upload(self, path: Path) -> dict:
        def post():
            with path.open("rb") as fh:  # reopened for the retry: the first attempt consumed the stream
                return self.http.post("/files", files=[("files", (path.name, fh))])
        f = _unwrap(self._send(post).json(), "files", "items")  # contract: 202 FileSummary[]
        f = f[0] if isinstance(f, list) else f
        if not f.get("duplicate_of"):  # a duplicate's id is the EARLIER file (maybe another user's): never delete it in cleanup
            self.uploaded.append(f["id"])
        return f

    def config(self) -> dict:
        return self.get("/config")  # admin; non-secret pipeline settings in effect

    def cleanup(self) -> list[str]:
        """Delete every file this run uploaded so the next run on identical bytes gets no duplicate_of. Returns ids that failed."""
        bad = []
        for fid in self.uploaded:
            try:
                self._send(lambda: self.http.delete(f"/files/{fid}"))
            except httpx.HTTPError as e:  # e.g. 404/405 while DELETE /files/{id} is not built: log, keep going, report the ids
                print(f"cleanup: could not delete file {fid}: {e}", file=sys.stderr)
                bad.append(fid)
        return bad

    def wait(self, file_id: str) -> dict:
        end = time.monotonic() + self.timeout_s
        while time.monotonic() < end:
            f = self.get(f"/files/{file_id}")
            if f.get("status") in DONE:
                return f
            time.sleep(0.25)  # fine polling: wall time is only a cross-check, server_s is the main figure
        return {"id": file_id, "status": "failed", "error_code": "eval_timeout"}

    def summaries(self, file_id: str) -> list[dict]:
        """Every InvoiceSummary of a file (paged: a stream file can hold more than 100 invoices, diag H8)."""
        out, off = [], 0
        while True:
            items = _unwrap(self.get("/invoices", params={"file_id": file_id, "limit": 100, "offset": off}), "items")
            out += items
            off += len(items)
            if len(items) < 100:
                return out

    def invoices(self, file_id: str) -> list[dict]:
        # the list endpoint returns summaries (no subtotal/tax/customer_name/field_meta/line_items): read each invoice's detail
        invs = [_flat(self.get(f"/invoices/{i['id']}")) for i in self.summaries(file_id)]
        return sorted(invs, key=lambda i: (i["page_from"] is None, i["page_from"] or 0, str(i["id"])))  # document order, whatever the list order

    def runs(self, invoice_id: str) -> list[dict]:
        h = _unwrap(self.get(f"/invoices/{invoice_id}/history"), "runs", "extraction_runs")
        return [{"provider": r.get("provider"), "model": r.get("model"), "prompt_version": r.get("prompt_version"), "schema_version": r.get("schema_version"), "usage": r.get("usage") or {}}
                for r in h if isinstance(r, dict) and ("usage" in r or "provider" in r)]

    def system_info(self) -> dict:
        try:
            return self.http.get("/readyz").json()  # whatever the system reports about readers and models, stored verbatim
        except Exception:
            return {}

    @staticmethod
    def server_seconds(f: dict) -> float | None:
        """created_at to the moment the terminal status was reached (updated_at, or the end of the latest stage if later). Server clock only."""
        try:
            iso = lambda s: datetime.fromisoformat(s.replace("Z", "+00:00"))
            end = iso(f["updated_at"])
            for st in f.get("stages") or []:
                if st.get("duration_ms") is not None and st.get("started_at"):
                    end = max(end, iso(st["started_at"]) + timedelta(milliseconds=st["duration_ms"]))
            return (end - iso(f["created_at"])).total_seconds()
        except (KeyError, TypeError, ValueError):
            return None

    def process_file(self, path: Path) -> dict:
        """wall_s: upload until the terminal status was seen (the client's view of processing time); readback_s: the GETs
        that read the results back afterwards, kept apart so they never inflate the latency."""
        t0 = time.perf_counter()
        up = self.upload(path)
        fid = up.get("id") or up.get("file_id")
        f = self.wait(fid)
        t1 = time.perf_counter()
        ok = f.get("status") in ("completed", "completed_with_errors")
        invs = self.invoices(fid) if ok else []
        runs = [r for i in invs if i["id"] for r in self.runs(i["id"])]  # every invoice of the file: an over-split document costs more than its first part
        return {"file_id": fid, "wall_s": t1 - t0, "readback_s": time.perf_counter() - t1, "status": f.get("status"), "error_code": f.get("error_code"), "duplicate_of": up.get("duplicate_of") or f.get("duplicate_of"), "server_s": self.server_seconds(f),
                "documents": f.get("documents") or [], "stages": f.get("stages") or [], "invoices": invs, "runs": runs, "page_engines": page_engines(f, invs)}

    def process(self, sample) -> dict:
        """One sample in, one file through the whole pipeline. Several scan pages are merged into one PDF first."""
        with tempfile.TemporaryDirectory() as t:
            return self.process_file(upload_path(sample, Path(t)))

    def reconcile(self, left_id: str, right_id: str, timeout_s: float = 300) -> list[dict]:
        r = self.http.post("/reconciliations", json={"left_file_id": left_id, "right_file_id": right_id})
        r.raise_for_status()
        rid = r.json().get("id")
        end = time.monotonic() + timeout_s
        while True:
            body = self.get(f"/reconciliations/{rid}")
            if body.get("status", "completed") in ("completed", "failed"):
                break
            if time.monotonic() > end:
                raise SystemExit(f"reconciliation {rid} did not finish within {timeout_s:.0f}s")
            time.sleep(2)
        # contracts section 8: an item names invoices by left_id/right_id only; resolve them through each file's invoice list.
        # Keyed by the register (left) number, else the PDF's extracted number (a misread there is a product result).
        nums = {i["id"]: i.get("invoice_number") for f in (left_id, right_id) for i in self.summaries(f)}
        out = []
        for i in _unwrap(body, "items"):
            ln, rn = nums.get(i.get("left_id")), nums.get(i.get("right_id"))
            out.append({"invoice_number": ln or rn, "left_number": ln, "right_number": rn, "outcome": i.get("outcome"), "diffs": i.get("diffs") or {}, "notes": i.get("notes") or []})
        return out
