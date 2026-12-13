"""Synthetic invoice generator with exact ground truth.

    python -m eval.synth.generate --n 300 --seed 7 --out data/synth

Output (the records are sampled first with Faker, then rendered Jinja2 -> WeasyPrint):
  NNNN/truth.json   nine fields + line_items, template, split, locale, has_discount, ...
  NNNN/clean.pdf    the rendered invoice
  NNNN/scan.png     page 1 of clean.pdf, rasterised (pypdfium2) and degraded
  NNNN/scan_2.png   ... one more degraded PNG per extra page (scan_3.png, ...)
  register.xlsx / register.csv / register_mismatches.json   spreadsheet twin, with injected mismatches
  streams/stream_NN.pdf + streams/boundaries.json           concatenated invoices, 1-based page ranges
  (those two sets mix dev and test invoices: dev iteration only. The final run uses the held-out sets, built afterwards
   from the existing test-split NNNN/ folders only, never re-rendering them:
     python -m eval.synth.generate --heldout --out data/synth  ->  register_test.* and streams_test/)
Money is a 2-decimal string (Decimal arithmetic only), dates are ISO, currency is ISO 4217.
Templates t01-t12 are split "dev", t13-t18 "test".
"""
import argparse
import csv
import json
import random
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal as D
from pathlib import Path

import jinja2
import openpyxl
import pypdfium2 as pdfium
import weasyprint
from faker import Faker
from pypdf import PdfReader, PdfWriter

from .degrade import degrade

TDIR = Path(__file__).parent / "templates"
TEMPLATES = [f"t{i:02d}" for i in range(1, 19)]
Q = D("0.01")
FONT_DIR = Path(__file__).parent / "fonts"
FAMILIES = ["Liberation Sans", "Liberation Serif", "Liberation Mono", "Cousine", "Carlito", "Caladea", "Lato", "Roboto", "Noto Sans", "Noto Serif", "Open Sans", "Cabin"]


def _font_css() -> str:  # bundled fonts only: "Synth <Family>" exists on no host, so no silent fallback
    out = []
    for fam in FAMILIES:
        for w, wt in (("Regular", 400), ("Bold", 700)):
            f = next(FONT_DIR.glob(f"{fam.replace(' ', '')}-{w}.*"))
            out.append(f'@font-face{{font-family:"Synth {fam}";font-weight:{wt};src:url("{f.as_uri()}")}}')
    return "".join(out)


BASE = _font_css() + "*{box-sizing:border-box} body{margin:0} table{border-collapse:collapse} .r{text-align:right} .nw{white-space:nowrap} tr{break-inside:avoid} thead{display:table-header-group} body{font-variant-ligatures:none}"
LOCALE_FMT = {  # number separators, date format, currency
    "en_US": dict(dec=".", thou=",", date="%m/%d/%Y", cur="USD", sym="$", pre=True, lang="en"),
    "en_GB": dict(dec=".", thou=",", date="%d/%m/%Y", cur="GBP", sym="£", pre=True, lang="en"),
    "de_DE": dict(dec=",", thou=".", date="%d.%m.%Y", cur="EUR", sym="€", pre=False, lang="de"),
    "fr_FR": dict(dec=",", thou=" ", date="%d/%m/%Y", cur="EUR", sym="€", pre=False, lang="fr"),
}
RATES = {"en_US": ["0.0725", "0.08"], "en_GB": ["0.20"], "de_DE": ["0.19", "0.07"], "fr_FR": ["0.20", "0.055"]}
# label variant sets (chosen by template number); keys: no bill sub tax total
LABELS = {
    "en": [dict(no="Invoice No", bill="Bill To", sub="Subtotal", tax="Tax", total="Total"),
           dict(no="Invoice #", bill="Customer", sub="Net Amount", tax="Sales Tax", total="Grand Total"),
           dict(no="Bill No", bill="Sold To", sub="Sub-total", tax="VAT", total="Amount Due")],
    "de": [dict(no="Rechnung Nr", bill="Rechnung an", sub="Zwischensumme", tax="MwSt", total="Gesamtbetrag"),
           dict(no="Rechnungsnummer", bill="Kunde", sub="Nettobetrag", tax="Steuer", total="Summe"),
           dict(no="Beleg-Nr", bill="Empfänger", sub="Nettosumme", tax="USt", total="Endbetrag")],
    "fr": [dict(no="Facture N°", bill="Facturé à", sub="Sous-total", tax="TVA", total="Total TTC"),
           dict(no="N° de facture", bill="Client", sub="Montant HT", tax="Taxe", total="Montant à payer"),
           dict(no="Réf.", bill="Destinataire", sub="Total HT", tax="Droits", total="Net à payer")],
}
COMMON = {
    "en": dict(title=("Invoice", "Credit Note"), date=["Date", "Invoice Date", "Issued"], due="Due", desc="Description", qty="Qty", unit="Unit Price", amt="Amount",
               disc="Discount", ship="Shipping", pay="Payment due within 30 days.", note="All amounts in {c}."),
    "de": dict(title=("Rechnung", "Gutschrift"), date=["Datum", "Rechnungsdatum", "Ausgestellt"], due="Fällig", desc="Beschreibung", qty="Menge", unit="Einzelpreis", amt="Betrag",
               disc="Rabatt", ship="Versand", pay="Zahlbar innerhalb von 30 Tagen.", note="Alle Beträge in {c}."),
    "fr": dict(title=("Facture", "Avoir"), date=["Date", "Date de facture", "Émise le"], due="Échéance", desc="Désignation", qty="Qté", unit="Prix unitaire", amt="Montant",
               disc="Remise", ship="Livraison", pay="Paiement sous 30 jours.", note="Montants en {c}."),
}
THINGS = {
    "en": ["Steel bracket", "Cable set", "Consulting hour", "Printer paper", "Office chair", "LED lamp", "Hosting plan", "Safety gloves", "Pallet wrap", "Server rack", "Training day", "Copper pipe", "Desk mat", "Router", "Maintenance visit"],
    "de": ["Stahlwinkel", "Kabelsatz", "Beratungsstunde", "Druckerpapier", "Bürostuhl", "LED-Lampe", "Hosting-Paket", "Schutzhandschuhe", "Palettenfolie", "Serverschrank", "Schulungstag", "Kupferrohr", "Schreibunterlage", "Router", "Wartungseinsatz"],
    "fr": ["Équerre en acier", "Jeu de câbles", "Heure de conseil", "Papier imprimante", "Chaise de bureau", "Lampe LED", "Offre d'hébergement", "Gants de sécurité", "Film palette", "Baie serveur", "Journée de formation", "Tuyau de cuivre", "Sous-main", "Routeur", "Visite de maintenance"],
}
OMIT = {"customer_name": "bill", "tax": "tax", "subtotal": "sub"}


def q(x: D) -> D:
    return x.quantize(Q, ROUND_HALF_UP)


def money(d: D, loc: str, sym: bool = False) -> str:
    f = LOCALE_FMT[loc]
    s = f"{abs(d):,.2f}".replace(",", "\0").replace(".", f["dec"]).replace("\0", f["thou"])
    if sym:
        s = f["sym"] + s if f["pre"] else s + " " + f["sym"]
    return "-" + s if d < 0 else s


def s2(d: D) -> str:
    return f"{d:.2f}"


def sample_record(i: int, seed: int, plan: dict, n_items: int) -> dict:
    """Pure data: truth (without pages) plus the display context."""
    rng = random.Random(seed * 100003 + i)
    loc = rng.choice(list(LOCALE_FMT))
    f, lang = LOCALE_FMT[loc], LOCALE_FMT[loc]["lang"]
    fake = Faker(loc)
    fake.seed_instance(seed * 100003 + i)
    tpl = TEMPLATES[i % 18]
    credit, omitted = i in plan["credit"], plan["omit"].get(i)
    lab, com = LABELS[lang][int(tpl[1:]) % 3], COMMON[lang]
    forbidden = [lab[OMIT[omitted]].lower()] if omitted else []
    while True:  # resample until no omitted label appears incidentally in the text
        def party():
            nm = fake.company() if rng.random() < 0.6 else fake.name()
            return {"name": nm, "lines": [fake.street_address(), f"{fake.postcode()} {fake.city()}"]}
        sup, cus = party(), party()
        items = []
        for _ in range(n_items):
            qty = D(rng.choice([1, 1, 2, 3, 5, 10, 12])) if rng.random() < 0.85 else D(rng.randint(5, 80)) / 10
            unit = q(D(rng.randint(500, 90000)) / 100)
            if credit:
                qty = -qty
            items.append({"desc": f"{rng.choice(THINGS[lang])} {rng.randint(10, 999)}", "qty": D(format(qty.normalize(), "f")), "unit": unit, "amount": q(qty * unit)})
        blob = " ".join([sup["name"], *sup["lines"], *(i_["desc"] for i_ in items)]).lower()
        if not any(w in blob for w in forbidden):
            break
    sub = sum((i_["amount"] for i_ in items), D(0))
    disc = ship = D(0)
    has_discount = i in plan["discount"]
    if has_discount:
        kind = rng.choice(["disc", "ship", "both"])
        sgn = -1 if credit else 1
        if kind in ("disc", "both"):
            disc = q(sub * D(rng.choice(["0.05", "0.10", "0.15"])))
        if kind in ("ship", "both"):
            ship = sgn * q(D(rng.randint(500, 4000)) / 100)
    tax = q((sub - disc) * D(rng.choice(RATES[loc])))
    total = sub - disc + ship + tax
    inv_date = date(2025, 1, 1) + timedelta(days=rng.randint(0, 700))
    d0 = lambda x: x.strftime(f["date"])
    number = f"{rng.choice(['INV', 'RE', 'FA', 'B'])}-{inv_date.year}-{i + 1:04d}"
    tot = []
    if omitted != "subtotal":
        tot.append(dict(label=lab["sub"], value=money(sub, loc), kind="sub"))
    if disc:
        tot.append(dict(label=com["disc"], value=money(-disc, loc), kind="adj"))
    if ship:
        tot.append(dict(label=com["ship"], value=money(ship, loc), kind="adj"))
    if omitted != "tax":
        tot.append(dict(label=lab["tax"], value=money(tax, loc), kind="tax"))
    tot.append(dict(label=lab["total"], value=money(total, loc, True), kind="grand"))
    if omitted == "tax":
        total = sub - disc + ship  # no tax line on the page: the total carries none
        tot[-1]["value"] = money(total, loc, True)
    ctx = dict(
        title=com["title"][credit], sup=sup, cus=None if omitted == "customer_name" else cus,
        L=dict(lab, **{k: com[k] for k in ("due", "desc", "qty", "unit", "amt", "pay")}, date=com["date"][int(tpl[1:]) % 3]),
        number=number, date=d0(inv_date), due=d0(inv_date + timedelta(days=30)), note=com["note"].format(c=f["cur"]),
        rows=[dict(desc=x["desc"], qty=str(x["qty"]).replace(".", f["dec"]), unit=money(x["unit"], loc), amount=money(x["amount"], loc)) for x in items], tot=tot,
    )
    truth = {
        "document_type": "credit_note" if credit else "invoice",
        "invoice_number": number, "invoice_date": inv_date.isoformat(), "supplier_name": sup["name"],
        "customer_name": None if omitted == "customer_name" else cus["name"],
        "subtotal": None if omitted == "subtotal" else s2(sub), "tax": None if omitted == "tax" else s2(tax),
        "total": s2(total), "currency": f["cur"],
        "line_items": [{"description": x["desc"], "quantity": str(x["qty"]), "unit_price": s2(x["unit"]), "amount": s2(x["amount"])} for x in items],
        "template": tpl, "split": "test" if int(tpl[1:]) >= 13 else "dev", "locale": loc, "has_discount": has_discount,
        "adjustments": {"discount": s2(-disc) if disc else None, "shipping": s2(ship) if ship else None},
        "omitted": omitted, "omitted_label": lab[OMIT[omitted]] if omitted else None,
    }
    return {"truth": truth, "ctx": ctx}


def render(env, rec) -> bytes:
    html = env.get_template(rec["truth"]["template"] + ".html").render(c=rec["ctx"], base=BASE)
    return weasyprint.HTML(string=html, base_url=str(TDIR)).write_pdf()


def plan_for(n: int, rng: random.Random) -> dict:
    idx = list(range(n))
    pick = lambda rate: set(rng.sample(idx, min(n, max(1, round(rate * n)))))
    return {
        "discount": pick(0.20), "credit": pick(0.05), "multi": pick(0.25),
        "omit": {i: rng.choice(list(OMIT)) for i in pick(0.10)},
    }


def write_register(out: Path, truths: list[dict], rng: random.Random, ids: list[int] | None = None, suffix: str = "", rate: float = 0.04):
    ids = list(range(len(truths))) if ids is None else ids  # ids[i] is the NNNN folder of truths[i]
    fake = Faker("en_US")
    fake.seed_instance(rng.randrange(2**32))
    k = max(1, round(rate * len(truths)))
    pool = list(range(len(truths)))
    rng.shuffle(pool)
    changed, removed = pool[:k], set(pool[k:2 * k])
    rows, mism = [], []
    for i, t in enumerate(truths):
        if i in removed:
            mism.append(dict(kind="row_removed", invoice_number=t["invoice_number"], sample=f"{ids[i]:04d}"))
            continue
        row = {c: t[c] for c in ("invoice_number", "invoice_date", "supplier_name", "customer_name", "subtotal", "tax", "total", "currency")}
        if i in changed:
            row["total"] = s2(D(t["total"]) + rng.choice([D("10.00"), D("-25.50"), D("100.00")]))
            mism.append(dict(kind="total_changed", invoice_number=t["invoice_number"], sample=f"{ids[i]:04d}", invoice_total=t["total"], register_total=row["total"]))
        rows.append(row)
    for j in range(k):
        row = dict(invoice_number=f"REG-ONLY-{j + 1:04d}", invoice_date="2026-01-15", supplier_name=fake.company(), customer_name=fake.company(), subtotal=None, tax=None, total=s2(D(rng.randint(10000, 900000)) / 100), currency="USD")
        rows.insert(rng.randrange(len(rows) + 1), row)
        mism.append(dict(kind="row_added", invoice_number=row["invoice_number"], sample=None))
    cols = list(rows[0])
    with (out / f"register{suffix}.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, cols)
        w.writeheader()
        w.writerows({c: "" if v is None else v for c, v in r.items()} for r in rows)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(cols)
    for r in rows:
        ws.append([D(v) if c in ("subtotal", "tax", "total") and v is not None else v for c, v in r.items()])
    wb.save(out / f"register{suffix}.xlsx")
    (out / f"register{suffix}_mismatches.json").write_text(json.dumps(mism, indent=1))


def write_streams(out: Path, n: int, pages: list[int], rng: random.Random, ids: list[int] | None = None, suffix: str = ""):
    """ids given (held-out): every id is used exactly once, in streams of 2-5 invoices (a lone leftover joins the last stream)."""
    sd = out / f"streams{suffix}"
    sd.mkdir(exist_ok=True)
    order = list(range(n)) if ids is None else list(ids)
    rng.shuffle(order)
    if ids is None:
        groups, pos = [], 0
        for s in range(max(1, n // 30)):
            grp = order[pos:pos + rng.randint(2, 5)] if s < max(1, n // 30) - 1 else order[pos:pos + 5]
            grp = grp or order[:2]
            pos += len(grp)
            groups.append(grp)
    else:
        groups, pos = [], 0
        while pos < len(order):
            k = rng.randint(2, 5)
            k += (len(order) - pos - k == 1)
            groups.append(order[pos:pos + k])
            pos += k
    bounds = {}
    for s, grp in enumerate(groups):
        w, p, b = PdfWriter(), 1, []
        for i in grp:
            r = PdfReader(out / f"{i:04d}" / "clean.pdf")
            for pg in r.pages:
                w.add_page(pg)
            b.append(dict(invoice=f"{i:04d}", page_from=p, page_to=p + len(r.pages) - 1))
            p += len(r.pages)
        name = f"stream_{s + 1:02d}.pdf"
        w.write(sd / name)
        bounds[name] = b
    (sd / "boundaries.json").write_text(json.dumps(bounds, indent=1))


def generate_heldout(out: Path, seed: int = 7, split: str = "test") -> dict:
    """Register and streams built only from the existing `split` invoices under out/ (read, never re-rendered). Deterministic in seed.
    Written beside the dev-iteration sets: register_<split>.{xlsx,csv} + register_<split>_mismatches.json, streams_<split>/.
    The register uses 8% per mismatch kind (the dev one 4%): 4 per kind from 96 invoices is too few to report per kind."""
    out = Path(out)
    ids = [i for i in range(10**4) if (out / f"{i:04d}" / "truth.json").is_file() and json.loads((out / f"{i:04d}" / "truth.json").read_text())["split"] == split]
    truths = [json.loads((out / f"{i:04d}" / "truth.json").read_text()) for i in ids]
    write_register(out, truths, random.Random(seed + 1), ids, f"_{split}", rate=0.08)
    write_streams(out, len(ids), [], random.Random(seed + 2), ids, f"_{split}")
    return {"ids": ids}


def generate(out: Path, n: int = 300, seed: int = 7, scans: bool = True, stop_pages: int | None = None) -> Path:
    """scans=False skips the degraded PNGs; stop_pages (scale set): stop after the invoice whose clean PDF crosses that many pages
    (n is then only the size of the sampling plan) and write no register or streams."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(TDIR), autoescape=True)
    plan = plan_for(n, random.Random(seed))
    truths, pages = [], []
    for i in range(n):
        n_items = 3 + (i * 7 + seed) % 6
        if i in plan["multi"]:
            n_items = 60
        while True:
            rec = sample_record(i, seed, plan, n_items)
            pdf = render(env, rec)
            pc = len(PdfReader(__import__("io").BytesIO(pdf)).pages)
            if i not in plan["multi"] or pc >= 2:
                break
            n_items += 40  # ponytail: grow until the template really spills onto page 2
        d = out / f"{i:04d}"
        d.mkdir(exist_ok=True)
        (d / "clean.pdf").write_bytes(pdf)
        rec["truth"]["pages"] = pc
        (d / "truth.json").write_text(json.dumps(rec["truth"], indent=1, ensure_ascii=False))
        doc = pdfium.PdfDocument(d / "clean.pdf")
        rng = random.Random(seed * 7919 + i)
        for p in range(pc if scans else 0):
            im = degrade(doc[p].render(scale=120 / 72).to_pil(), rng)
            im.save(d / ("scan.png" if p == 0 else f"scan_{p + 1}.png"))
        truths.append(rec["truth"])
        pages.append(pc)
        if stop_pages and sum(pages) >= stop_pages:
            return out
    write_register(out, truths, random.Random(seed + 1))
    write_streams(out, n, pages, random.Random(seed + 2))
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=300)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", default="data/synth")
    ap.add_argument("--heldout", action="store_true", help="only build register_test.* and streams_test/ from the existing test-split folders in --out")
    a = ap.parse_args()
    if a.heldout:
        print(len(generate_heldout(Path(a.out), a.seed)["ids"]), "test invoices")
    else:
        generate(Path(a.out), a.n, a.seed)
