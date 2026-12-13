import asyncio
import json
from datetime import date
from decimal import Decimal

import pytest

from docintel.ai.prompts import load_prompt
from docintel.ai.provider import LLMContextOverflow, LLMInvalidOutput, LLMRefused
from docintel.ai.schema import DateField, HeaderFields, LineItem, NumField, SecondRead, StrField
from docintel.pipeline.confidence import (
    CALIBRATION,
    NOT_RUN,
    agree,
    agreements,
    arithmetic_ok,
    features,
    score,
)
from docintel.pipeline.ground import Grounded
from docintel.pipeline.verify import repair, repair_candidates, second_read
from docintel.types import Line, PageText, Span
from tests.fakes import FakeLLM

with open(CALIBRATION) as fh:
    C = json.load(fh)

FEATURES = {"bias", "grounded_exact", "grounded_fuzzy", "inferred", "ocr_conf", "agree",
            "disagree", "arith_ok", "arith_fail", "source_text_layer", "source_sheet",
            "ambiguous"}  # fmt: skip


def grounded(**kw: object) -> Grounded:
    base: dict[str, object] = {"value": Decimal("10.00"), "status": "exact", "score": 1.0,
                               "evidence": [], "ocr_conf": 0.9, "notes": [],
                               "rejected": None}  # fmt: skip
    return Grounded.model_validate({**base, **kw})


def f(**kw: object) -> dict[str, float]:
    g = kw.pop("g", {})
    assert isinstance(g, dict)
    agreement, arith = kw.get("agreement"), kw.get("arith")
    assert agreement is None or isinstance(agreement, bool)
    assert arith is None or isinstance(arith, bool)
    return features("total", grounded(**g), agreement, arith)


def S(value: str | None, *ev: str) -> StrField:
    return StrField(raw_text=value, evidence=list(ev), value=value)


def D(value: str | None, *ev: str) -> DateField:
    return DateField(raw_text=value, evidence=list(ev), value=value)


def N(value: float | None, *ev: str) -> NumField:
    return NumField(raw_text=None if value is None else str(value), evidence=list(ev), value=value)


def ln(lid: str, text: str) -> Line:
    return Line(id=lid, text=text, bbox=(0.0, 0.0, 1.0, 1.0),
                spans=[Span(text=text, bbox=(0.0, 0.0, 1.0, 1.0), conf=0.95)])  # fmt: skip


@pytest.fixture
def pages3() -> list[PageText]:
    lines = [
        ln("p1l1", "ACME Corp"),
        ln("p1l2", "Invoice No: INV-1001   Date: 2026-03-04"),
        ln("p1l3", "Bill to: Globex Ltd   Total USD 110.00"),
    ]
    return [PageText(page_no=1, width=100, height=100, source="ocr", lines=lines)]


@pytest.fixture
def lines3(pages3: list[PageText]) -> dict[str, Line]:
    return {line.id: line for p in pages3 for line in p.lines}


HEADER = HeaderFields(
    invoice_number=S("INV-1001", "p1l2"), invoice_date=D("2026-03-04", "p1l2"),
    supplier_name=S("ACME Corp", "p1l1"), customer_name=S("Globex Ltd", "p1l3"),
    subtotal=N(None), tax=N(None), total=N(110.0, "p1l3"), currency=S("USD", "p1l3"),
)  # fmt: skip


@pytest.fixture
def fake_llm() -> FakeLLM:
    read = SecondRead(document_type="invoice", fields=HEADER)
    return FakeLLM({"extract": [S("INV-1001", "p1l2"), D("2026-03-04", "p1l2"),
                                S("ACME Corp", "p1l1")], "verify": read})  # fmt: skip


# ---------------------------------------------------------------- brief tests


def test_clean_field_is_above_threshold_and_disagreement_drops_it_below() -> None:
    assert score(f(g={"status": "exact", "ocr_conf": 0.98}, agreement=True, arith=True), C) > 0.85
    assert score(f(g={"status": "exact", "ocr_conf": 0.98}, agreement=False, arith=True), C) < 0.85


def test_null_value_scores_zero() -> None:
    assert score(f(g={"status": "ungrounded", "value": None}), C) == 0.0
    assert score(f(g={"status": "absent", "value": None}, agreement=True), C) == 0.0


def test_inferred_currency_is_capped() -> None:
    feats = features("currency", grounded(status="inferred", value="USD", ocr_conf=1.0), True, None)
    assert score(feats, C) <= 0.60
    assert score({**feats, "source_sheet": 1.0, "agree": 5.0}, C) == 0.60  # cap, not luck


def test_more_good_signals_never_lower_the_score() -> None:
    base = f(g={"status": "fuzzy", "ocr_conf": 0.7})
    assert score(f(g={"status": "fuzzy", "ocr_conf": 0.7}, agreement=True), C) >= score(base, C)
    assert score(f(g={"status": "exact", "ocr_conf": 0.7}), C) >= score(base, C)


def test_agree_semantics() -> None:
    assert agree("total", grounded(value=Decimal("10.00")), 10.0) is True
    # R55: a null on either side is no second opinion, never a disagreement
    assert agree("tax", grounded(value=None, status="absent"), None) is None
    assert agree("tax", grounded(value=None, status="absent"), 1.5) is None
    assert agree("total", grounded(value=Decimal("10.00")), None) is None


def test_repair_is_targeted_and_bounded(
    fake_llm: FakeLLM, pages3: list[PageText], lines3: dict[str, Line]
) -> None:
    names = ["invoice_number", "invoice_date", "supplier_name", "customer_name"]
    out, results = asyncio.run(repair(["line_items", *names], pages3, lines3, fake_llm))
    assert len(fake_llm.calls) == 3 and "line_items" not in out and len(results) == 3
    assert set(out) == {"invoice_number", "invoice_date", "supplier_name"}


def test_repaired_value_must_ground(
    fake_llm: FakeLLM, pages3: list[PageText], lines3: dict[str, Line]
) -> None:
    fake_llm.responses["extract"] = StrField(raw_text="ZZZ", evidence=["p1l1"], value="ZZZ")
    out, results = asyncio.run(repair(["invoice_number"], pages3, lines3, fake_llm))
    assert out == {} and len(results) == 1  # an ungrounded answer still cost a call


# ---------------------------------------------------------------- features


def test_calibration_file_holds_every_feature_and_the_neutral_ocr_conf() -> None:
    assert set(C) >= FEATURES and C["fitted"] is False and C["ocr_conf_neutral"] == 0.85
    assert set(f()) == FEATURES


def test_synthetic_ocr_conf_is_neutral() -> None:
    hi = features("total", grounded(ocr_conf=0.9), True, True, ocr_conf_known=False)
    lo = features("total", grounded(ocr_conf=0.2), True, True, ocr_conf_known=False)
    assert hi["ocr_conf"] == lo["ocr_conf"] == C["ocr_conf_neutral"]
    assert features("total", grounded(ocr_conf=0.2), True, True)["ocr_conf"] == 0.2


def test_features_use_status_not_raw_score() -> None:
    merged = grounded(value="ACME Corp", status="fuzzy", score=0.9)
    folded = grounded(value="ACME Corp", status="fuzzy", score=1.0)
    assert features("supplier_name", merged, None, None) == features(
        "supplier_name", folded, None, None
    )
    fuzzy_perfect = features("supplier_name", folded, None, None)
    assert fuzzy_perfect["grounded_fuzzy"] == 1.0 and fuzzy_perfect["grounded_exact"] == 0.0


def test_feature_flags() -> None:
    g = grounded(value=date(2026, 3, 4), notes=["ambiguous_date"])
    feats = features("invoice_date", g, False, None, source="sheet")
    assert feats["ambiguous"] == 1.0 and feats["disagree"] == 1.0 and feats["agree"] == 0.0
    assert feats["source_sheet"] == 1.0 and feats["source_text_layer"] == 0.0
    assert feats["arith_ok"] == feats["arith_fail"] == 0.0
    assert features("total", grounded(), None, False, source="text_layer")["arith_fail"] == 1.0
    assert features("total", grounded(), None, False, source="text_layer")["source_text_layer"] == 1


def test_score_ignores_non_coefficient_keys() -> None:
    assert 0.0 < score(f(), C) < 1.0  # C holds "fitted": false and "ocr_conf_neutral"


# ---------------------------------------------------------------- agree


@pytest.mark.parametrize(
    "name,a,b,expected",
    [
        ("total", Decimal("10.00"), 10.0, True),
        ("total", Decimal("10.0"), 10.00, True),
        ("total", Decimal("10.00"), 10.01, False),
        ("total", Decimal("1234.56"), 1234.56, True),
        ("total", Decimal("10.00"), 1e30, False),  # no InvalidOperation
        ("invoice_date", date(2026, 3, 4), "2026-03-04", True),
        ("invoice_date", date(2026, 3, 4), "2026-04-03", False),
        ("invoice_date", date(2026, 3, 4), "not a date", False),
        ("invoice_number", "INV-1001", "inv 1001", True),
        ("invoice_number", "INV-1001", "INV-1002", False),
        ("supplier_name", "ACME Corp.", "acme  corp", True),
        ("supplier_name", "Café Noir", "Cafe Noir", True),
        ("supplier_name", "ACME Corp", "ACME Corporation", True),
        ("customer_name", "ACME Inc", "ACME", True),
        ("customer_name", "Globex S.A.", "globex", True),
        ("customer_name", "ACME Inc", "Globex Inc", False),
        ("supplier_name", "ACME Corp", "Globex", False),
        ("currency", "USD", "usd", True),
        ("currency", "USD", "EUR", False),
    ],
)
def test_agree_normalizes(name: str, a: object, b: object, expected: bool) -> None:
    assert agree(name, grounded(value=a), b) is expected


def test_agree_is_none_when_second_reader_did_not_run() -> None:
    assert agree("total", grounded(), NOT_RUN) is None
    assert agree("tax", grounded(value=None, status="absent"), NOT_RUN) is None


def test_agreements_all_none_when_second_read_missing() -> None:
    gs = {"total": grounded(value=Decimal("110.00")), "tax": grounded(value=None, status="absent"),
          "line_items": grounded()}  # fmt: skip
    assert agreements(gs, None) == {"total": None, "tax": None}
    assert agreements(gs, HEADER) == {"total": True, "tax": None}  # both null: no opinion (R55)


# ---------------------------------------------------------------- arithmetic


def item(amount: str | None, qty: str | None = None, price: str | None = None) -> LineItem:
    def d(x: str | None) -> Decimal | None:
        return None if x is None else Decimal(x)

    return LineItem(evidence=[], description="x", quantity=d(qty), unit_price=d(price),
                    amount=d(amount))  # fmt: skip


def inv(sub: str | None, tax: str | None, total: str | None) -> dict[str, Decimal | None]:
    return {k: None if v is None else Decimal(v)
            for k, v in (("subtotal", sub), ("tax", tax), ("total", total))}  # fmt: skip


def test_totals_tolerance_boundary() -> None:
    assert arithmetic_ok("total", inv("100.00", "10.00", "110.02"), []) is True
    assert arithmetic_ok("total", inv("100.00", "10.00", "110.03"), []) is False
    assert arithmetic_ok("tax", inv("100.00", "10.00", "109.98"), []) is True
    assert arithmetic_ok("tax", inv("100.00", "10.00", "109.97"), []) is False


def test_arithmetic_none_for_non_amount_or_missing_inputs() -> None:
    assert arithmetic_ok("invoice_number", inv("1", "1", "2"), []) is None
    assert arithmetic_ok("total", inv("100.00", None, "110.00"), []) is None
    assert arithmetic_ok("subtotal", inv("100.00", None, None), []) is None
    assert arithmetic_ok("total", inv(None, None, None), [item("1.00")]) is None


def test_lines_sum_tolerance_scales_with_line_count() -> None:
    three = [item("33.34"), item("33.34"), item("33.35")]  # 100.03, tolerance 0.03
    assert arithmetic_ok("subtotal", inv("100.00", None, None), three) is True
    three[2] = item("33.36")  # 100.04
    assert arithmetic_ok("subtotal", inv("100.00", None, None), three) is False
    twenty = [item("5.00")] * 19 + [item("5.10")]  # 100.10, tolerance capped at 0.10
    assert arithmetic_ok("subtotal", inv("100.00", None, None), twenty) is True
    twenty[-1] = item("5.11")
    assert arithmetic_ok("subtotal", inv("100.00", None, None), twenty) is False


def test_lines_matching_total_do_not_fail_subtotal() -> None:
    lines = [item("60.00"), item("50.00")]  # tax-inclusive lines: sum is the total
    assert arithmetic_ok("subtotal", inv("100.00", None, "110.00"), lines) is None
    assert arithmetic_ok("subtotal", inv("100.00", "10.00", "110.00"), lines) is True
    assert arithmetic_ok("total", inv(None, None, "110.00"), lines) is True


def test_any_failing_check_fails_the_field() -> None:
    lines = [item("100.00")]
    assert arithmetic_ok("subtotal", inv("100.00", "10.00", "120.00"), lines) is False


def test_lines_with_a_missing_amount_skip_the_sum_check() -> None:
    assert arithmetic_ok("subtotal", inv("100.00", None, None), [item("1.00"), item(None)]) is None


def test_line_arithmetic_boundary() -> None:
    assert arithmetic_ok("line_items", {}, [item("29.99", "3", "9.99")]) is True  # 29.97
    assert arithmetic_ok("line_items", {}, [item("30.00", "3", "9.99")]) is False
    assert arithmetic_ok("line_items", {}, [item("30.00")]) is None


# ---------------------------------------------------------------- second reader


def test_second_read_is_text_only_verify_stage(fake_llm: FakeLLM, pages3: list[PageText]) -> None:
    got = asyncio.run(second_read(pages3, fake_llm))
    assert got is not None and got[0] == HEADER
    call = fake_llm.calls[0]
    assert call["stage"] == "verify" and call["images"] == [] and call["schema"] is SecondRead
    assert call["system"] == load_prompt("verify")[0]
    assert isinstance(call["text"], str) and call["text"].startswith("<document>")


@pytest.mark.parametrize(
    "err", [LLMRefused(), LLMInvalidOutput(), LLMContextOverflow(estimate=2, limit=1)]
)
def test_second_read_failure_returns_none(
    err: Exception, fake_llm: FakeLLM, pages3: list[PageText]
) -> None:
    fake_llm.responses["verify"] = err
    assert asyncio.run(second_read(pages3, fake_llm)) is None


# ---------------------------------------------------------------- repair


def test_repair_candidates() -> None:
    gs = {
        "invoice_number": grounded(value=None, status="ungrounded"),
        "customer_name": grounded(value=None, status="absent"),
        "supplier_name": grounded(value="ACME", status="fuzzy"),
        "total": grounded(),
        "tax": grounded(),
        "subtotal": grounded(value=None, status="ungrounded"),
    }
    arith = {"total": False, "tax": True, "supplier_name": False}
    assert repair_candidates(gs, arith) == ["invoice_number", "total", "subtotal"]


def test_repair_asks_one_field_after_the_document(
    fake_llm: FakeLLM, pages3: list[PageText], lines3: dict[str, Line]
) -> None:
    fake_llm.responses["extract"] = N(110.0, "p1l3")
    out, results = asyncio.run(repair(["total", "total"], pages3, lines3, fake_llm))
    assert out == {"total": N(110.0, "p1l3")} and len(fake_llm.calls) == 1
    assert [r.parsed for r in results] == [N(110.0, "p1l3")]
    call = fake_llm.calls[0]
    assert call["stage"] == "extract" and call["schema"] is NumField and call["images"] == []
    assert call["system"] == load_prompt("extract")[0]
    text = call["text"]
    assert isinstance(text, str) and "`total`" in text.split("</document>")[1]


def test_failed_repair_keeps_old_value_and_others_still_run(
    fake_llm: FakeLLM, pages3: list[PageText], lines3: dict[str, Line]
) -> None:
    fake_llm.responses["extract"] = [LLMRefused(), D("2026-03-04", "p1l2"), S(None)]
    out, results = asyncio.run(
        repair(["invoice_number", "invoice_date", "supplier_name"], pages3, lines3, fake_llm)
    )
    assert out == {"invoice_date": D("2026-03-04", "p1l2")}  # null re-ask is no repair
    assert len(results) == 2  # the refused call has no result


def test_repair_concurrency_is_bounded(pages3: list[PageText], lines3: dict[str, Line]) -> None:
    llm = FakeLLM({"extract": S("ACME Corp", "p1l1")}, delay=0.02)
    names = ["invoice_number", "supplier_name", "customer_name"]
    asyncio.run(repair(names, pages3, lines3, llm, concurrency=2))
    assert llm.peak == 2 and len(llm.calls) == 3


def test_repair_takes_error_level_fields_first(
    pages3: list[PageText], lines3: dict[str, Line]
) -> None:
    bad = grounded(value=None, status="ungrounded")
    gs = {"invoice_date": bad, "customer_name": bad, "subtotal": bad, "currency": bad,
          "tax": grounded(), "total": grounded(), "invoice_number": grounded()}  # fmt: skip
    failing = repair_candidates(gs, {"tax": False, "total": False})
    assert failing == ["invoice_date", "total", "currency", "customer_name", "subtotal", "tax"]
    llm = FakeLLM({"extract": [D(None), N(None), S(None)]})
    asyncio.run(repair(list(reversed(failing)), pages3, lines3, llm, concurrency=1))
    asked = [str(c["text"]).split("</document>")[1] for c in llm.calls]
    assert len(asked) == 3 and all(
        f"`{n}`" in a for n, a in zip(("invoice_date", "total", "currency"), asked, strict=True)
    )


def test_neutral_ocr_conf_only_for_ocr_fields() -> None:
    g = grounded(ocr_conf=1.0)
    text_layer = features("total", g, None, None, source="text_layer", ocr_conf_known=False)
    assert text_layer["ocr_conf"] == 1.0
    assert features("total", g, None, None, source="sheet", ocr_conf_known=False)["ocr_conf"] == 1


def test_an_all_null_second_read_is_neutral_not_disagreement() -> None:
    """R55 live finding: the local second reader returned every field null; a grounded exact
    value must then score as "not run", not be pushed under the review threshold."""
    from docintel.ai.schema import HeaderFields

    nulls = HeaderFields.model_validate(
        {n: {"raw_text": None, "evidence": [], "value": None} for n in HeaderFields.model_fields}
    )
    g = {"supplier_name": grounded(value="Sophie Klemm")}
    assert agreements(g, nulls) == {"supplier_name": None}
    feats = features("supplier_name", g["supplier_name"], None, None, source="text_layer")
    assert feats["disagree"] == 0.0 and score(feats, C) > 0.85


def test_second_read_commits_the_document_type_before_any_field() -> None:
    """R55 live finding: with the eight fields as the top-level object, the local model's first
    decoded choice was `invoice_number.raw_text: null`, and greedy decoding then nulled every
    field on 40-60 % of documents (all of them German or French in the first probe, then
    English ones too). The extractor never did, because its first key is `document_type`. The
    second reader's schema now opens the same way."""
    schema = SecondRead.model_json_schema()
    assert list(schema["properties"]) == ["document_type", "fields"]
    assert list(SecondRead.model_fields["fields"].annotation.model_fields) == list(  # type: ignore[union-attr]
        HeaderFields.model_fields
    )


def test_an_unsettled_ambiguous_date_never_scores_above_review() -> None:
    """I5: exact, agreed, text-layer and still a day/month guess: capped below 0.85."""
    g = grounded(value=date(2026, 3, 4), notes=["ambiguous_date"], ocr_conf=1.0)
    feats = features("invoice_date", g, True, None, source="text_layer")
    assert score(feats, C) <= 0.60
    settled = grounded(value=date(2026, 3, 4), notes=["date_order_dmy"], ocr_conf=1.0)
    assert score(features("invoice_date", settled, True, None, source="text_layer"), C) > 0.85
