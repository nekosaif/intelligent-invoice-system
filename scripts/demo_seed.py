"""Seed the running stack with the walkthrough's mixed file set (docs/walkthrough-script.md).

    make demo                      # creates the demo user, then runs this
    make demo-clean                # erases what the last run uploaded (python scripts/demo_seed.py --delete)

Run inside the eval project (it reuses eval.synth.generate and eval.client.Api):
    DEMO_EMAIL=... DEMO_PASSWORD=... EVAL_CA_BUNDLE=secrets/caddy-root.crt \
      uv run --project eval python scripts/demo_seed.py [--seed N] [--base-url URL]

Files, written to data/demo/<seed>/ and uploaded in this order:
  1. invoice-digital.pdf    one synthetic invoice with a text layer; one field is left off the page
  2. receipt-scan.png       a scanned receipt: the first CORD validation image if data/cord exists (never the test
                            split, which the evaluation uploads), else a degraded scan of another synthetic invoice
  3. three-invoices.pdf     three synthetic invoices concatenated into one PDF
  4. locked.pdf             a password-protected PDF (rejected as `encrypted`)
  5. register.csv           the three invoices of file 3 as a register, one total changed; uploaded only after file 3
                            has finished; register rows and PDF invoices are different source classes, so they are never flagged as
                            duplicates of each other (ruling R57) — reconciliation compares them instead
Also written, not uploaded: upload-live.pdf, a sixth invoice for the presenter to drag in during the recording.
Only one-page invoices without discounts are used, so the issues the review screen shows are the planted ones.
The register is written here from truth.json (eval's write_register would also drop and add rows).
The uploaded file IDs go to data/demo/uploaded.json. --delete erases those and any upload-live.pdf of the same size that
the presenter dragged in (needs an admin; the demo user is one).
"""

import argparse
import csv
import io
import json
import os
import sys
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # `eval` is a folder at the repo root, not an installed package

from eval.client import Api  # noqa: E402
from eval.synth.generate import generate  # noqa: E402
from pypdf import PdfReader, PdfWriter  # noqa: E402

DEMO = ROOT / "data" / "demo"
MANIFEST = DEMO / "uploaded.json"
N_SYNTH = 16  # enough one-page invoices for every role at most seeds
REGISTER_COLS = (
    "invoice_number", "invoice_date", "supplier_name", "customer_name", "subtotal", "tax", "total", "currency"
)


def build(seed: int) -> tuple[list[Path], Path, dict]:
    """Write the five files; return (first four, register, notes for the presenter)."""
    out = DEMO / str(seed)
    synth = generate(out / "synth", n=N_SYNTH, seed=seed)
    truths = [json.loads((synth / f"{i:04d}" / "truth.json").read_text()) for i in range(N_SYNTH)]
    # One-page invoices without discounts or credit notes, so the demo's issues are the planted ones.
    plain = [
        i for i, t in enumerate(truths) if t["document_type"] == "invoice" and t["pages"] == 1 and not t["has_discount"]
    ]
    # The digital invoice must show a null field that is not on the page: a sample with an omitted field.
    digital = next((i for i in plain if truths[i]["omitted"]), None)
    rest = [i for i in plain if i != digital and not truths[i]["omitted"]]
    if digital is None or len(rest) < 5:
        sys.exit(f"seed {seed} gave too few plain invoices; try another --seed")
    stream, spare, scan = rest[:3], rest[3], rest[4]

    files = [out / "invoice-digital.pdf", out / "receipt-scan.png", out / "three-invoices.pdf", out / "locked.pdf"]
    files[0].write_bytes((synth / f"{digital:04d}" / "clean.pdf").read_bytes())
    # Not uploaded: the presenter drags this one in live to show progress.
    (out / "upload-live.pdf").write_bytes((synth / f"{spare:04d}" / "clean.pdf").read_bytes())

    # CORD validation, never the test split: the evaluation uploads the test images and a duplicate would spoil its run.
    cord = sorted((ROOT / "data" / "cord" / "validation").glob("*.png"))
    files[1].write_bytes((cord[0] if cord else synth / f"{scan:04d}" / "scan.png").read_bytes())

    w, pages = PdfWriter(), []
    for i in stream:
        first = len(w.pages) + 1
        for pg in PdfReader(synth / f"{i:04d}" / "clean.pdf").pages:
            w.add_page(pg)
        pages.append(f"{truths[i]['invoice_number']}: pages {first}-{len(w.pages)}")
    w.write(files[2])

    # Same recipe as services/parser/tests/conftest.py::_encrypted_pdf (a user password, so it cannot be opened).
    lock = PdfWriter()
    lock.add_blank_page(100, 100)
    lock.encrypt("secret")
    buf = io.BytesIO()
    lock.write(buf)
    files[3].write_bytes(buf.getvalue())

    register = out / "register.csv"
    changed = truths[stream[1]]
    with register.open("w", newline="") as fh:
        cw = csv.writer(fh)
        cw.writerow(REGISTER_COLS)
        for i in stream:
            row = {c: truths[i][c] for c in REGISTER_COLS}
            if truths[i] is changed:
                row["total"] = f"{Decimal(row['total']) + Decimal('100.00'):.2f}"
            cw.writerow(["" if row[c] is None else row[c] for c in REGISTER_COLS])

    t = truths[digital]
    notes = {
        "digital invoice": f"{t['invoice_number']}, field left off the page: {t['omitted']}",
        "three-invoices.pdf": "; ".join(pages),
        "register mismatch": f"{changed['invoice_number']}: total {changed['total']} in the PDF, "
        f"{Decimal(changed['total']) + Decimal('100.00'):.2f} in the register",
        "scanned receipt": "CORD validation image" if cord else "degraded synthetic invoice scan (no data/cord)",
        "drag in live": str(out / "upload-live.pdf"),
    }
    return files, register, notes


def upload(api: Api, path: Path, ids: list[str]) -> str:
    f = api.upload(path)
    if f.get("duplicate_of"):  # same bytes already in the system: not ours to delete
        api.uploaded.remove(f["id"])
        print(f"  {path.name}: already uploaded as {f['duplicate_of']}")
        return f["duplicate_of"]
    ids.append(f["id"])
    MANIFEST.write_text(json.dumps(ids))
    return f["id"]


def seed_stack(api: Api, seed: int) -> None:
    # The PDFs are not byte-stable (WeasyPrint stamps them), so a second set would be a new file with the same supplier
    # and number and every invoice would carry a duplicate_invoice error. One set at a time.
    if MANIFEST.exists() and json.loads(MANIFEST.read_text()):
        sys.exit("a demo set is already uploaded: run make demo-clean first")
    files, register, notes = build(seed)
    api.login()
    ids: list[str] = []
    started = {p.name: upload(api, p, ids) for p in files}
    for name, fid in started.items():
        f = api.wait(fid)
        print(f"  {name}: {f.get('status')}{' (' + f['error_code'] + ')' if f.get('error_code') else ''}")
    rid = upload(api, register, ids)
    f = api.wait(rid)
    print(f"  {register.name}: {f.get('status')}")
    print("\nFor the presenter:")
    for k, v in notes.items():
        print(f"  {k}: {v}")
    print(f"\nUploaded file IDs: {MANIFEST.relative_to(ROOT)} (erase them with make demo-clean)")


def live_uploads(api: Api) -> list[str]:
    """IDs of upload-live.pdf files the presenter dragged in: same name and same size as one written here."""
    sizes = {p.stat().st_size for p in DEMO.glob("*/upload-live.pdf")}
    found, offset = [], 0
    while sizes:
        page = api.http.get("/files", params={"limit": 100, "offset": offset}).json()["items"]
        found += [f["id"] for f in page if f["original_name"] == "upload-live.pdf" and f["size_bytes"] in sizes]
        if len(page) < 100:
            break
        offset += 100
    return found


def delete(api: Api) -> None:
    if not MANIFEST.exists():
        sys.exit("nothing to delete: no data/demo/uploaded.json")
    api.login()
    api.uploaded = json.loads(MANIFEST.read_text()) + live_uploads(api)
    failed = api.cleanup()
    MANIFEST.write_text(json.dumps(failed))
    print(f"erased {len(api.uploaded) - len(failed)} file(s); {len(failed)} left")
    if failed:
        sys.exit(1)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--seed", type=int, default=2026, help="synthetic data seed (default 2026)")
    ap.add_argument("--base-url", default=os.environ.get("EVAL_BASE_URL", "https://localhost:8443"))
    ap.add_argument("--delete", action="store_true", help="erase the files the last run uploaded")
    a = ap.parse_args()
    email, password = os.environ.get("DEMO_EMAIL"), os.environ.get("DEMO_PASSWORD")
    if not email or not password:
        sys.exit("set DEMO_EMAIL and DEMO_PASSWORD (make demo does)")
    api = Api(a.base_url, email, password, timeout_s=1800)
    delete(api) if a.delete else seed_stack(api, a.seed)


if __name__ == "__main__":
    main()
