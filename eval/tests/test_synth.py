import csv, hashlib, json, re
from decimal import Decimal as D
from pathlib import Path

import pytest
from pypdf import PdfReader

from eval.synth.generate import generate

N, SEED = 20, 7


def gen(out: Path, n=N, seed=SEED) -> Path:
    generate(out, n=n, seed=seed)
    return out


def truths(root: Path):
    return [json.loads(p.read_text()) for p in sorted(root.glob("[0-9][0-9][0-9][0-9]/truth.json"))]


def digest(root: Path, name: str) -> str:
    h = hashlib.sha256()
    for p in sorted(root.glob(f"[0-9][0-9][0-9][0-9]/{name}")):
        h.update(p.read_bytes())
    return h.hexdigest()


def pdf_text(p: Path) -> str:
    return "".join("".join(pg.extract_text().split()) for pg in PdfReader(p).pages)


@pytest.fixture(scope="module")
def root(tmp_path_factory):
    return gen(tmp_path_factory.mktemp("synth"))


@pytest.fixture(scope="module")
def samples(root):
    return truths(root)


def test_same_seed_same_truth(tmp_path):
    a, b = gen(tmp_path / "a", n=6, seed=7), gen(tmp_path / "b", n=6, seed=7)
    assert digest(a, "truth.json") == digest(b, "truth.json")
    assert (a / "register.csv").read_bytes() == (b / "register.csv").read_bytes()


def test_truth_is_arithmetically_consistent(samples):
    assert len(samples) == N
    for t in samples:
        if t["subtotal"]:
            assert sum(D(i["amount"]) for i in t["line_items"]) == D(t["subtotal"])
        if not t["has_discount"] and t["subtotal"] and t["tax"]:
            assert D(t["subtotal"]) + D(t["tax"]) == D(t["total"])
        for v in (t["subtotal"], t["tax"], t["total"], *(i["amount"] for i in t["line_items"])):
            assert v is None or re.fullmatch(r"-?\d+\.\d{2}", v)
        assert re.fullmatch(r"\d{4}-\d\d-\d\d", t["invoice_date"])
        assert t["locale"] in {"en_US", "en_GB", "de_DE", "fr_FR"}


def test_templates_are_split_not_samples(samples):
    dev = {t["template"] for t in samples if t["split"] == "dev"}
    test = {t["template"] for t in samples if t["split"] == "test"}
    assert dev and test and dev.isdisjoint(test)
    for t in samples:
        assert (t["split"] == "test") == (int(t["template"][1:]) >= 13)


def test_omitted_field_is_null_in_truth_and_absent_from_pdf(root, samples):
    om = [(t, pdf_text(root / f"{i:04d}" / "clean.pdf")) for i, t in enumerate(samples) if t["omitted"]]
    assert om, "seed must produce at least one omission"
    for t, text in om:
        assert t[t["omitted"]] is None and "".join(t["omitted_label"].split()) not in text


def test_present_fields_are_in_pdf(root, samples):
    for i, t in enumerate(samples):
        text = pdf_text(root / f"{i:04d}" / "clean.pdf")
        assert "".join(t["supplier_name"].split()) in text and t["invoice_number"] in text


def test_scan_pages_and_multipage(root, samples):
    assert any(t["pages"] >= 2 for t in samples)
    for i, t in enumerate(samples):
        d = root / f"{i:04d}"
        assert len(PdfReader(d / "clean.pdf").pages) == t["pages"]
        assert all((d / ("scan.png" if p == 1 else f"scan_{p}.png")).stat().st_size > 1000 for p in range(1, t["pages"] + 1))


def test_stream_boundaries_match_page_counts(root):
    b = json.loads((root / "streams" / "boundaries.json").read_text())
    assert b
    for name, bounds in b.items():
        count = len(PdfReader(root / "streams" / name).pages)
        assert bounds[0]["page_from"] == 1 and bounds[-1]["page_to"] == count
        assert all(x["page_to"] + 1 == y["page_from"] for x, y in zip(bounds, bounds[1:]))


def test_register_mismatches_are_recorded(root, samples):
    mm = json.loads((root / "register_mismatches.json").read_text())
    assert {m["kind"] for m in mm} == {"total_changed", "row_removed", "row_added"}
    rows = list(csv.DictReader((root / "register.csv").open()))
    nums = {r["invoice_number"] for r in rows}
    for m in mm:
        if m["kind"] == "row_removed":
            assert m["invoice_number"] not in nums
        if m["kind"] == "row_added":
            assert m["invoice_number"] in nums
    assert (root / "register.xlsx").exists()


def test_templates_differ_and_locale_formats(tmp_path):
    from eval.synth.generate import LOCALE_FMT, money, TEMPLATES
    assert money(D("1234.5"), "en_US") == "1,234.50"
    assert money(D("1234.5"), "de_DE") == "1.234,50"
    assert money(D("1234.5"), "fr_FR") == "1\u00a0234,50"
    assert len(TEMPLATES) == 18 and set(LOCALE_FMT) == {"en_US", "en_GB", "de_DE", "fr_FR"}
    html = [(Path(__file__).parents[1] / "synth/templates" / f"{t}.html").read_text() for t in TEMPLATES]
    assert len(set(html)) == 18


def test_degrade_leaves_no_augraphy_cache(tmp_path, monkeypatch):
    import random
    from PIL import Image
    from eval.synth.degrade import degrade
    monkeypatch.chdir(tmp_path)
    out = degrade(Image.new("L", (300, 400), 255), random.Random(1))
    assert out.size == (300, 400) and not list(tmp_path.iterdir())


def test_template_fonts_resolve_to_bundled_files():
    import re
    from eval.synth.generate import FONT_DIR, FAMILIES, TEMPLATES, TDIR
    for t in TEMPLATES:
        fams = set(re.findall(r'font:[^;}]*?"([^"]+)"', (TDIR / f"{t}.html").read_text()))
        assert fams and all(f.startswith("Synth ") and f[6:] in FAMILIES for f in fams), (t, fams)
    for fam in FAMILIES:
        assert all(list(FONT_DIR.glob(f"{fam.replace(' ', '')}-{w}.*")) for w in ("Regular", "Bold")), fam
    assert (FONT_DIR / "LICENSES.md").exists()


def test_rendered_pdf_embeds_bundled_fonts(tmp_path):
    # "Synth <Family>" exists on no system, so an embedded font proves @font-face was used
    import io, jinja2, random
    from eval.synth.generate import TDIR, TEMPLATES, plan_for, render, sample_record
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(TDIR), autoescape=True)
    plan = plan_for(18, random.Random(7))
    for i in (4, 10):  # t05 Carlito, t11 Open Sans
        rec = sample_record(i, 7, plan, 3)
        names = set()
        for pg in PdfReader(io.BytesIO(render(env, rec))).pages:
            names |= {str(f.get_object()["/BaseFont"]) for f in pg["/Resources"]["/Font"].values()}
        want = {4: "Synth-Carlito", 10: "Synth-Open-Sans"}[i]
        assert any(want in n for n in names), names


def test_pins_are_exact():
    import re
    deps = re.findall(r'^\s+"([^"]+)",', (Path(__file__).parents[1] / "pyproject.toml").read_text(), re.M)
    assert deps and all("==" in d for d in deps), deps
