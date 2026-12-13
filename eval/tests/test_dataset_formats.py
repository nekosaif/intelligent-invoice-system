"""Real-format examples from the local CORD/SROIE/synthetic labels (sample ids in the ids): truth through the loaders, a correct
prediction in the usual model styles must score "correct", a wrong one "wrong"."""
import pytest

from eval.datasets import cord, sroie
from eval.metrics import classify, parse_money


def _cord(sub=None, tot=None, menu=None):
    return cord.map_truth({"sub_total": sub or {}, "total": tot or {}, "menu": menu or []})


@pytest.mark.parametrize("raw,want", [
    ("60.000", "60000"), ("1,944,000", "1944000"), ("8,181", "8181"), ("Rp 36.000", "36000"), ("Rp.118.000", "118000"), ("Rp. 99,000", "99000"),
    ("9.500,00", "9500.00"), ("45,000.00", "45000.00"), ("Rp 165000.00", "165000.00"), ("*46000", "46000"), ("@120,000", "120000"), ("Rp.0", "0"), ("0.00", "0.00"),
    ("4.664", "4664"), ("818", "818"), ("-", None), ("", None), (None, None),
])
def test_cord_money_styles(raw, want):
    assert cord._money(raw) == want


def test_cord_list_valued_price_takes_first_token():  # sample 0099 tax_price ['6,818', '0'] (not 68180); sample 0013 subtotal ['46.636', '46.636']
    assert _cord(sub={"tax_price": ["6,818", "0"], "subtotal_price": ["46.636", "46.636"]})["tax"] == "6818"
    assert _cord(sub={"subtotal_price": ["46.636", "46.636"]})["subtotal"] == "46636"


def test_cord_unpriced_modifier_sublines_are_not_rows():  # sample 0046 '100%', 0048 '25%'/'Less Ice', 0070 '=*LARGE*=='; priced sub-lines (even 0) stay
    t = _cord(menu=[{"nm": "TEA", "cnt": "1", "price": "10.000", "sub": [{"nm": "100%"}, {"nm": "Less Ice"}, {"nm": "Pearl", "cnt": "1", "price": "0"}, {"nm": "Jelly", "price": "5.000"}]}])
    assert [r["description"] for r in t["line_items"]] == ["TEA", "Pearl", "Jelly"]


@pytest.mark.parametrize("field,truth,pred", [("total", "60000", "60000.00"), ("total", "60000", "60,000"), ("total", "1944000", "1,944,000.00"), ("amount", "9500.00", "9500"),
                                              ("unit_price", "120000", "120,000"), ("tax", "4664", "4664.0"), ("quantity", "2", "2.0")])
def test_amounts_correct(field, truth, pred):
    assert classify(field, truth, pred) == "correct"


@pytest.mark.parametrize("field,truth,pred", [("total", "60000", "6000"), ("total", "60000", "60000.5"), ("total", "1944000", "194400"), ("tax", "4664", "4.664")])
def test_amounts_wrong(field, truth, pred):
    assert classify(field, truth, pred) == "wrong"


@pytest.mark.parametrize("raw,want", [  # SROIE test labels, ids from data/sroie/test (index)
    ("15/01/2019", "2019-01-15"), ("20-11-17", "2017-11-20"), ("23.03.18", "2018-03-23"), ("22 MAR 18", "2018-03-22"), ("07 MAR 2018", "2018-03-07"), ("03/03/18", "2018-03-03"),
    ("22-03-2018", "2018-03-22"), ("23/2/2018", "2018-02-23"), ("1/8/2018", "2018-08-01"), ("27/MAR/2018", "2018-03-27"), ("28-FEB-2018", "2018-02-28"),
    ("2018/03/27", "2018-03-27"), ("4/22/2018", "2018-04-22"), ("2016-07-31", "2016-07-31"),
])
def test_sroie_dates_truth_and_prediction(raw, want):
    t = sroie.map_truth({"company": "X", "date": raw, "total": "1.00"})["invoice_date"]
    assert t == want and classify("invoice_date", t, want) == "correct" and classify("invoice_date", t, "2030-01-01") == "wrong"


@pytest.mark.parametrize("raw,want", [("193.00", "193.00"), ("$8.20", "8.20"), ("RM7.42", "7.42"), ("RM 10.60", "10.60"), ("RM408.45", "408.45"), ("205.5", "205.5"), ("-6.42", "-6.42")])
def test_sroie_totals(raw, want):  # ids 0000, 0020, 0075, 0087, 0111, 0126, 0200
    t = sroie.map_truth({"company": "X", "date": "01/01/2018", "total": raw})["total"]
    assert t == want and classify("total", t, want.replace(".00", "")) == "correct" and classify("total", t, "9999.99") == "wrong"


def test_synth_amount_styles():  # truth is always plain 2-decimal; predictions may carry either locale's separators
    for pred in ("1234.56", "1,234.56", "1.234,56", "1234,56", "€1.234,56", "$1,234.56"):
        assert parse_money(pred) == parse_money("1234.56"), pred
    assert classify("total", "-21662.10", "-21,662.10") == "correct" and classify("total", "8371.03", "8371.30") == "wrong"


def test_currency_prefix_period_is_not_a_separator():  # CORD 0017 total_price 'Rp. 91,000' was read as 91.000
    assert _cord(tot={"total_price": "Rp. 91,000"})["total"] == "91000" and parse_money("Rp. 91,000") == 91000
    assert classify("total", "91000", "Rp. 91,000") == "correct" and classify("total", "12.50", "RM.12.50") == "correct"
