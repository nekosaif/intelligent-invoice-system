"""Grounding and normalization (spec §7.2, §8): is each extracted value printed on the page?

Every non-null value must be found in the lines the model cited; otherwise it is nulled and the
candidate kept in `rejected`. Only cited lines are searched, so cost is linear in what is cited.

Interface notes for callers: money values (subtotal, tax, total, line amount) come back as
Decimal kept as printed (to NUMERIC(18,4)); quantity and unit_price as exact Decimal.
`ground_line_item` returns `(LineItem | None, notes)`:
None means the row was dropped (nothing grounded it), and grounded
numeric cells hold Decimal, never float.
"""

import re
import unicodedata
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from typing import Literal, NamedTuple

from pydantic import BaseModel
from rapidfuzz import fuzz

from docintel.ai.schema import DateField, LineItem, NumField, StrField
from docintel.types import Line

Status = Literal["exact", "fuzzy", "inferred", "ungrounded", "absent"]


class Grounded(BaseModel):
    value: str | Decimal | date | None
    status: Status
    score: float
    evidence: list[dict[str, object]]  # [{line_id, page_no, bbox}] of the matched spans
    ocr_conf: float
    notes: list[str]
    rejected: dict[str, str] | None  # {"value": ..., "reason": ...}


# ---------------------------------------------------------------- amounts

_GROUPERS = " '\u2019\u00a0\u202f\u2009"  # thousands only, never a decimal mark
# Digit runs joined by single separators. A grouper joins only when exactly three digits follow.
_NUM = re.compile(
    r"(?<![\w.,])\.\d{1,2}(?!\d|[.,]\d)"  # ".50", "$.99"; never "RM.12.50"
    r"|(?<!\d)\d+(?:(?:[.,]|[" + _GROUPERS + r"](?=\d{3}(?!\d)))\d+)*"
)
_CUR = r"(?:[$€£₹¥]|[A-Z]{1,3}\$?)"
_LEAD_MINUS = re.compile(r"(?:^|[^\w])[-\u2212\u2013]" + _CUR + r"?$")
# Inside "(...)" only a symbol, or an ISO code then a symbol, may precede an accounting negative:
# "(45.00)", "($45.00)", "(USD $45.00)". Bare letters never do: "(VAT 12.00)", "(USD 45.00)".
_OPEN_PAREN = re.compile(r"\((?:([A-Z]{3}) ?)?([A-Z]{0,2}\$|[€£₹¥])? ?$")
_CLOSE_PAREN = re.compile(r"^\s?\)")  # "(45.00 USD)" is a converted amount, not a credit
_TRAIL_MINUS = re.compile(r"^[-\u2212](?!\w)")
_PERCENT = re.compile(r"\s?%")  # used with match(text, pos): no "^"
_CENT = Decimal("0.01")


def _thousands(groups: list[str]) -> bool:
    first, rest = groups[0], groups[1:]
    if 1 <= len(first) <= 3 and all(len(g) == 3 for g in rest):
        return True
    # Indian lakh grouping: 1,23,45,678
    return 1 <= len(first) <= 2 and len(rest[-1]) == 3 and all(len(g) == 2 for g in rest[:-1])


def _read(tok: str, dot_decimal: bool = False) -> Decimal | None:
    """One number token as printed -> Decimal, or None when its separators are malformed.

    A lone separator followed by exactly three digits is a thousands mark ("23.000" = 23000), for
    unit prices too (R40): 3+ fraction digits only when unambiguous ("1,234.567", "0.1250").
    dot_decimal=True (spreadsheet cells, I7): a lone "." is always the decimal point.
    """
    gpos = [i for i, c in enumerate(tok) if c in _GROUPERS]
    if gpos:
        if any(c in ".," for c in tok[: gpos[-1]]) or len(tok[: gpos[0]]) > 3:
            return None
        tok = "".join(c for c in tok if c not in _GROUPERS)
    seps = [i for i, c in enumerate(tok) if c in ".,"]
    if not seps:
        return Decimal(tok)
    kinds = {tok[i] for i in seps}
    if len(kinds) == 2:
        dec = seps[-1]
        if tok.count(tok[dec]) != 1:
            return None
        whole, frac = tok[:dec], tok[dec + 1 :]
        groups = whole.split("," if tok[dec] == "." else ".")
        return Decimal(f"{''.join(groups)}.{frac}") if _thousands(groups) else None
    groups = tok.split(tok[seps[0]])
    if len(groups) > 2:
        return Decimal("".join(groups)) if _thousands(groups) else None
    whole, frac = groups
    grouped = len(frac) == 3 and len(whole) <= 3 and whole.strip("0") != ""
    grouped = grouped and not (dot_decimal and tok[seps[0]] == ".")
    return Decimal(whole + frac) if grouped else Decimal(f"{whole}.{frac}")


def _amounts(
    text: str, split: bool = False, dot_decimal: bool = False
) -> Iterator[tuple[Decimal, int, int]]:
    """(amount, start, end) for every number in text, sign applied as printed (ruling R25).

    split=True also yields each space-grouped piece on its own ("2 150.00" -> 2 and 150.00):
    table cells separated by one space. dot_decimal: see _read.
    """
    taken = [(h[3], h[4]) for h in _dates(text)]

    def excluded(ps: int, pe: int) -> bool:
        return bool(
            _PERCENT.match(text, pe)  # a rate, never an amount
            # "555-123-4567", "2026-12-13": hyphen-chained digits are not amounts
            or (text[pe : pe + 1] == "-" and text[pe + 1 : pe + 2].isdigit())
            or (text[ps - 1 : ps] == "-" and ps >= 2 and text[ps - 2].isdigit())
            or any(s < pe and ps < e for s, e in taken)  # part of a date
        )

    for m in _NUM.finditer(text):
        tok, start = m.group(), m.start()
        pieces: list[tuple[str, int]] = []
        whole = _read(tok, dot_decimal)
        if whole is not None and not excluded(start, m.end()):
            pieces.append((tok, start))
        elif whole is not None:
            whole = None  # "2026-12-13 150.00": the space joined a date to an amount; split
        if (whole is None or split) and any(c in _GROUPERS for c in tok):
            pieces += [(p.group(), start + p.start()) for p in re.finditer(r"[\d.,]+", tok)]
        for ptok, pstart in dict.fromkeys(pieces):
            pend = pstart + len(ptok)
            if excluded(pstart, pend):
                continue
            r = _read(ptok, dot_decimal)
            if r is None:
                continue
            left, right = text[max(0, pstart - 6) : pstart], text[pend : pend + 6]
            paren = _OPEN_PAREN.search(text[max(0, pstart - 10) : pstart])
            negative = bool(
                _LEAD_MINUS.search(left)
                or _TRAIL_MINUS.match(right)
                or (
                    re.search(r"[.,\s'\u2019]", ptok)  # "(3)" is a count, "(3.00)" a credit
                    and paren
                    and (paren[1] is None or (paren[2] is not None and paren[1] in _ISO4217))
                    and _CLOSE_PAREN.match(right)
                )
            )
            yield (-r if negative else r), pstart, pend


def parse_amounts(text: str, dot_decimal: bool = False) -> list[Decimal]:
    return [a for a, _, _ in _amounts(text, dot_decimal=dot_decimal)]


# ---------------------------------------------------------------- dates

_MONTHS = {
    1: "january jan januar jänner janner janvier janv",
    2: "february feb februar février fevrier févr fevr fév fev",
    3: "march mar märz maerz marz mär mars",
    4: "april apr avril avr",
    5: "may mai",
    6: "june jun juni juin",
    7: "july jul juli juillet juil",
    8: "august aug août aout",
    9: "september sept sep septembre",
    10: "october oct oktober okt octobre",
    11: "november nov novembre",
    12: "december dec dezember dez décembre decembre déc",
}
_MONTH = {name: n for n, names in _MONTHS.items() for name in names.split()}
_MON = "(" + "|".join(sorted(_MONTH, key=len, reverse=True)) + r")(?![^\W\d_])\.?"
_YEAR = r"(\d{4}|\d{2})(?!\d)(?![.,]\d)"
_NUMERIC = re.compile(r"(?<!\d)(?<!\d[./-])(\d{1,2})([./-])(\d{1,2})\2" + _YEAR)
_ISO = re.compile(r"(?<!\d)(?<!\d[./-])(\d{4})([./-])(\d{1,2})\2(\d{1,2})(?!\d)(?![./-]\d)")
_DAY_FIRST = re.compile(
    r"(?<!\d)(?<!\d[.,])(\d{1,2})(?:st|nd|rd|th|er)?\.?[\s/-]*" + _MON + r"[\s,./-]*" + _YEAR,
    re.IGNORECASE,
)
_MONTH_FIRST = re.compile(
    r"(?<![^\W\d_])"
    + _MON
    + r"[\s./-]*(\d{1,2})(?!\d|[.,]\d{1,2}(?!\d))(?:st|nd|rd|th)?[\s,./-]*"
    + _YEAR,
    re.IGNORECASE,
)

# (date, ambiguous_day_month, two_digit_year, start, end)
_DateHit = tuple[date, bool, bool, int, int]


def _date(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _dates(text: str) -> list[_DateHit]:
    def year(s: str) -> int:
        return int(s) if len(s) == 4 else 2000 + int(s)  # as the extract prompt: 20xx

    hits: list[_DateHit] = []

    def add(y: str, m: int, d: int, amb: bool, s: int, e: int) -> None:
        if (got := _date(year(y), m, d)) is not None:
            hits.append((got, amb, len(y) == 2, s, e))

    for m in _ISO.finditer(text):
        add(m[1], int(m[3]), int(m[4]), False, m.start(), m.end())
    for m in _NUMERIC.finditer(text):
        a, b = int(m[1]), int(m[3])
        # Dotted numeric dates are day-first wherever they are written (02.07.2025 is
        # 2 July); no locale prints month.day.year. Only "/" and "-" leave the order open.
        amb = a <= 12 and b <= 12 and a != b and m[2] != "."
        if m[2] == "." and a <= 12 and b <= 12:
            add(m[4], b, a, False, m.start(), m.end())
            continue
        if a > 12 or amb or a == b:
            add(m[4], b, a, amb, m.start(), m.end())  # day first
        if b > 12 or amb:
            add(m[4], a, b, amb, m.start(), m.end())  # month first
    for m in _DAY_FIRST.finditer(text):
        add(m[3], _MONTH[m[2].casefold()], int(m[1]), False, m.start(), m.end())
    for m in _MONTH_FIRST.finditer(text):
        add(m[3], _MONTH[m[1].casefold()], int(m[2]), False, m.start(), m.end())
    return sorted(hits, key=lambda h: h[3])  # stable: day-first stays ahead of month-first


def parse_dates(text: str) -> list[tuple[date, bool]]:
    return [(d, amb) for d, amb, _, _, _ in _dates(text)]


# ---------------------------------------------------------------- normal forms

_LEGAL = {
    "inc", "llc", "ltd", "limited", "corp", "corporation", "co", "gmbh", "sa", "srl", "bv", "plc",
    "pty",
}  # fmt: skip


_INITIALS = re.compile(r"\b[^\W\d_](?:\.[^\W\d_]\b)+\.?")


def normalize_supplier(name: str) -> str:
    """Spec §8: casefold, strip punctuation, drop trailing legal suffixes ("S.A." -> "sa")."""
    s = re.sub(r"['\u2019]", "", name.casefold())
    # dots between single letters vanish ("s.a." -> "sa"); every other dot separates words
    s = _INITIALS.sub(lambda m: m.group().replace(".", ""), s)
    words = re.sub(r"[^\w\s]|_", " ", s).split()
    while len(words) > 1 and words[-1] in _LEGAL:
        words.pop()
    return " ".join(words)


def normalize_number(s: str) -> str:
    return "".join(c for c in s if c.isalnum()).upper()


# ---------------------------------------------------------------- currency

_ISO4217 = frozenset(
    """AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BOV BRL BSD BTN
    BWP BYN BZD CAD CDF CHE CHF CHW CLF CLP CNY COP COU CRC CUC CUP CVE CZK DJF DKK DOP DZD EGP ERN
    ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ GYD HKD HNL HRK HTG HUF IDR ILS INR IQD IRR ISK JMD
    JOD JPY KES KGS KHR KMF KPW KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP
    MRU MUR MVR MWK MXN MXV MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR RON
    RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SLL SOS SRD SSP STN SVC SYP SZL THB TJS TMT TND TOP
    TRY TTD TWD TZS UAH UGX USD USN UYI UYU UYW UZS VED VES VND VUV WST XAF XAG XAU XBA XBB XBC XBD
    XCD XCG XDR XOF XPD XPF XPT XSU XUA YER ZAR ZMW ZWG ZWL""".split()  # noqa: SIM905
)
# Dollar prefixes: a two-letter country prefix names the currency (explicit); a one-letter one
# is a symbol convention (inferred). Any other letter prefix (NZ$, S$) is ambiguous.
_DOLLAR = {"": ("USD", True), "US": ("USD", False), "CA": ("CAD", False), "AU": ("AUD", False),
           "HK": ("HKD", False), "C": ("CAD", True), "A": ("AUD", True),
           "R": ("BRL", True)}  # fmt: skip
_SYMBOL = {"€": "EUR", "£": "GBP", "₹": "INR"}
_SYMBOLS = re.compile(r"([A-Za-z]*)\$|([€£₹])|([¥￥])|(?<![A-Za-z])(kr)\.?(?![A-Za-z])", re.I)
_CODE = re.compile(r"(?<![A-Za-z])([A-Za-z]{3})(?![A-Za-z])")


def _symbols(text: str) -> Iterator[tuple[str | None, bool, int, int]]:
    """(code, or None when ambiguous; inferred; start; end) per currency symbol, longest first."""
    for m in _SYMBOLS.finditer(text):
        if m[2]:
            yield _SYMBOL[m[2]], True, m.start(), m.end()
        elif m[3] or m[4]:
            yield None, True, m.start(), m.end()
        else:
            prefix = m[1].upper()
            if len(prefix) > 3:  # "Total$": a word, not a prefix
                yield "USD", True, m.end() - 1, m.end()
            else:
                code, inferred = (
                    (prefix, False) if prefix in _ISO4217 else _DOLLAR.get(prefix, (None, True))
                )
                yield code, inferred, m.start(), m.end()


def normalize_currency(raw: str) -> tuple[str | None, bool]:
    """(ISO code, inferred_from_symbol). A printed code wins; ¥ and kr alone are (None, True)."""
    for m in _CODE.finditer(raw):
        if m[1].upper() in _ISO4217:
            return m[1].upper(), False
    for code, inferred, _, _ in _symbols(raw):
        return code, inferred
    return None, False


# ---------------------------------------------------------------- evidence


def _span_offsets(ln: Line) -> list[tuple[int, int]] | None:
    """Char range of each span in line.text, or None when the spans cannot be located."""
    out, cursor = [], 0
    for sp in ln.spans:
        i = ln.text.find(sp.text, cursor)
        if i < 0 or not sp.text:
            return None
        out.append((i, i + len(sp.text)))
        cursor = i + len(sp.text)
    return out


def _evidence(ln: Line, start: int, end: int) -> tuple[list[float], list[float]]:
    """Bbox and span confs for chars [start, end) of one line: the spans hit, else the line."""
    offsets = _span_offsets(ln)
    hit = [sp for sp, (s, e) in zip(ln.spans, offsets or [], strict=False) if s < end and e > start]
    return _union([sp.bbox for sp in hit] or [ln.bbox]), [sp.conf for sp in (hit or ln.spans)]


def _union(boxes: Sequence[Sequence[float]]) -> list[float]:
    return [min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes)]  # fmt: skip


def _ok(
    value: str | Decimal | date,
    status: Status,
    hits: list[tuple[str, Line, int, int]],
    source: str,
    score: float = 1.0,
    notes: list[str] | None = None,
) -> Grounded:
    last: dict[str, tuple[Line, int, int]] = {}  # one hit per line: the rightmost (totals sit
    for lid, ln, s, e in hits:  # at the right)
        if lid not in last or s > last[lid][1]:
            last[lid] = (ln, s, e)
    evidence: list[dict[str, object]] = []
    confs: list[float] = []
    for lid, (ln, s, e) in last.items():
        bbox, c = _evidence(ln, s, e)
        confs += c
        page = re.match(r"p(\d+)l", lid)
        evidence.append({"line_id": lid, "page_no": int(page[1]) if page else 0, "bbox": bbox})
    exact_source = source in ("text_layer", "sheet")  # text layer and cells: no reader error
    conf = 1.0 if exact_source else (sum(confs) / len(confs) if confs else 0.0)
    return Grounded(value=value, status=status, score=score, evidence=evidence, ocr_conf=conf,
                    notes=notes or [], rejected=None)  # fmt: skip


def _fail(value: object, reason: str) -> Grounded:
    return Grounded(value=None, status="ungrounded", score=0.0, evidence=[], ocr_conf=0.0,
                    notes=[], rejected={"value": str(value), "reason": reason})  # fmt: skip


# ---------------------------------------------------------------- text matching

_FOLD = str.maketrans("oils", "0115")  # OCR confusions, applied to both sides of fuzzy matching
_ID_TAIL = re.compile(r"[^\s\w]?[^\W_]|_")  # "/2026", "-A": the identifier goes on
_UNFOLDED_FLOOR = 80  # "acmecorp"/"acmec0rp" is 87.5, "inv1o01"/"inv1001" 85.7


def _norm(text: str) -> tuple[str, list[int]]:
    """Casefolded, accent-stripped alphanumerics, plus '.'/',' between two digits ("123.45" never
    equals "12345"). Returns the string and, per output char, its index in text.
    """
    out: list[str] = []
    pos: list[int] = []
    for i, ch in enumerate(text):
        if ch.isalnum():
            for c in unicodedata.normalize("NFKD", ch).casefold():
                if c.isalnum():  # drops the combining marks NFKD split off: "é" -> "e"
                    out.append(c)
                    pos.append(i)
        elif (
            ch in ".," and 0 < i < len(text) - 1 and text[i - 1].isdigit() and text[i + 1].isdigit()
        ):
            out.append(ch)
            pos.append(i)
    return "".join(out), pos


def _numeric(c: str) -> bool:
    return c.isdigit() or c in ".,"


def _skeleton(s: str) -> str:
    return "".join(c for c in s if _numeric(c))


class _Text:
    """Normalized cited text with, per char, its (cited index, line char) and its number run."""

    def __init__(self, s: str, pos: list[tuple[int, int]], lines: list[str]) -> None:
        self.s, self.pos = s, pos
        n = len(s)
        # next_word[k]: first index >= k where a printed word starts (every match must start one)
        self.next_word = [n] * (n + 1)
        for k in range(n - 1, -1, -1):
            c, i = pos[k]
            new_word = k == 0 or pos[k - 1][0] != c or not lines[c][i - 1 : i].isalnum()
            self.next_word[k] = k if new_word else self.next_word[k + 1]
        self.start, self.end = list(range(n)), list(range(1, n + 1))
        joined = [
            _numeric(s[k - 1]) and _numeric(s[k]) and pos[k][0] == pos[k - 1][0]
            and pos[k][1] - pos[k - 1][1] <= 1
            for k in range(n)
        ]  # fmt: skip
        for k in range(1, n):
            if joined[k]:
                self.start[k] = self.start[k - 1]
        for k in range(n - 2, -1, -1):
            if joined[k + 1]:
                self.end[k] = self.end[k + 1]

    def intact(self, v: str, ds: int, de: int) -> bool:
        """s[ds:de], widened to whole printed numbers, has exactly the digits of v."""
        ws = self.start[ds] if _numeric(self.s[ds]) else ds
        we = self.end[de - 1] if _numeric(self.s[de - 1]) else de
        if (ds - ws) + (we - de) > len(v):
            return False
        return _skeleton(v) == _skeleton(self.s[ws:we])

    def scan(self, v: str, ok: Callable[[int, int], bool]) -> tuple[int, int] | None:
        """Last occurrence of v that keeps numbers intact and passes ok. An occurrence starting
        inside a number run past its first char always fails, so a run is skipped whole: linear.
        """
        best = None
        i = self.s.find(v)
        while i >= 0:
            if self.next_word[i] != i:  # starts mid-word: jump to the next word start
                i = self.s.find(v, self.next_word[i])
                continue
            de = i + len(v)
            # the window equals v, so "numbers intact" is just "no number runs on past it"
            whole = (not _numeric(v[0]) or self.start[i] == i) and (
                not _numeric(v[-1]) or self.end[de - 1] == de
            )
            if whole and ok(i, de):
                best = (i, de)
            i = self.s.find(v, self.end[i] if _numeric(self.s[i]) else i + 1)
        return best


def _ground_text(
    name: str, value: str, cited: list[tuple[str, Line]], source: str
) -> Grounded | Literal["not_in_evidence", "invalid_value"]:
    v, vpos = _norm(unicodedata.normalize("NFC", value))
    if not v:
        return "invalid_value"
    parts: list[str] = []
    pos: list[tuple[int, int]] = []  # (cited index, char index in that line)
    for k, (_, ln) in enumerate(cited):
        t, p = _norm(ln.text)
        parts.append(t)
        pos += [(k, i) for i in p]
    raw = [ln.text for _, ln in cited]
    text = _Text("".join(parts), pos, raw)
    t = text.s
    # Word breaks inside the value between two letters or two digits must be breaks on the
    # page too: "Acme Inc" is not "Acmeinc". Letter/digit changes need none ("INV-1" ~ "INV1").
    breaks = [
        k for k in range(1, len(v))
        if vpos[k] - vpos[k - 1] > 1 and v[k - 1].isalpha() == v[k].isalpha()
    ]  # fmt: skip

    def ends(ds: int, de: int) -> bool:
        """Whole printed words at both ends. An invoice number must also not stop inside a longer
        identifier: "INV-100" is not in "INV-100/2026" or "INV-100-A" ("INV-100." is fine)."""
        (k0, a), (k1, b) = pos[ds], pos[de - 1]
        line0, line1 = cited[k0][1].text, cited[k1][1].text
        if line0[a - 1 : a].isalnum() or line1[b + 1 : b + 2].isalnum():
            return False
        return not (name == "invoice_number" and _ID_TAIL.match(line1, b + 1))

    def bounded(ds: int, de: int) -> bool:
        """ends(), and the value's word breaks printed too."""
        if not ends(ds, de):
            return False
        if de - ds != len(v):  # fuzzy window with indels: ends only
            return True
        for k in breaks:
            (ka, x), (kb, y) = pos[ds + k - 1], pos[ds + k]
            if ka == kb and y - x <= 1:
                return False
        return True

    def hits(ds: int, de: int) -> list[tuple[str, Line, int, int]]:
        by_line: dict[int, list[int]] = {}
        for k, i in pos[ds:de]:
            by_line.setdefault(k, []).append(i)
        return [(cited[k][0], cited[k][1], min(ix), max(ix) + 1) for k, ix in by_line.items()]

    if found := text.scan(v, bounded):
        return _ok(value, "exact", hits(*found), source)
    if breaks and (found := text.scan(v, ends)):  # "ACME Corp" on "ACMECORP": the reader
        return _ok(value, "fuzzy", hits(*found), source, score=0.9)  # dropped spaces
    if len(v) < 3 or len(v) > len(t):  # tiny strings: exact only
        return "not_in_evidence"
    vf = v.translate(_FOLD)
    folded = _Text(t.translate(_FOLD), pos, raw)

    def floor(ds: int, de: int) -> bool:
        # the fold is 1:1, so the window is the same unfolded; a floor there stops the fold
        # alone from matching ("150" on "See also", "111" on "Bill")
        return fuzz.ratio(v, t[ds:de]) >= _UNFOLDED_FLOOR

    if name == "invoice_number":  # identifiers: OCR confusions only, never edit distance
        found = folded.scan(vf, lambda ds, de: bounded(ds, de) and floor(ds, de))
        return _ok(value, "fuzzy", hits(*found), source) if found else "not_in_evidence"
    al = fuzz.partial_ratio_alignment(vf, folded.s, score_cutoff=90)
    if (
        al is None
        or not folded.intact(vf, al.dest_start, al.dest_end)
        or not floor(al.dest_start, al.dest_end)
        or not bounded(al.dest_start, al.dest_end)
    ):
        return "not_in_evidence"
    return _ok(value, "fuzzy", hits(al.dest_start, al.dest_end), source, score=al.score / 100)


# ---------------------------------------------------------------- fields

_MONEY = {"subtotal", "tax", "total", "amount"}
_CELLS = {"quantity", "unit_price", "amount"}


def _ground_number(
    name: str, value: float, cited: list[tuple[str, Line]], source: str
) -> Grounded | str:
    want = Decimal(str(value))

    def same(a: Decimal) -> bool:
        if name not in _MONEY:  # quantity and unit_price keep their own precision
            return a == want
        try:  # "equal at 2 decimals"
            return a.quantize(_CENT, ROUND_HALF_EVEN) == want.quantize(_CENT, ROUND_HALF_EVEN)
        except InvalidOperation:  # > 28 digits: a reference number, or a model 1e30
            return False

    found = [
        (lid, ln, s, e, a)
        for lid, ln in cited
        for a, s, e in _amounts(ln.text, split=name in _CELLS)
        if same(a)
    ]
    if not found:
        return "not_in_evidence"
    # money is stored as printed ("12.3456" stays 4 decimals): the last cited line's rightmost
    # match. found is in cited-line order, so max() over (line rank, offset) picks it.
    rank = {lid: k for k, (lid, _) in enumerate(cited)}
    got = max(found, key=lambda h: (rank[h[0]], h[2]))[4] if name in _MONEY else want
    return _ok(got, "exact", [h[:4] for h in found], source)


def _ground_date(value: str, cited: list[tuple[str, Line]], source: str) -> Grounded | str:
    want = date.fromisoformat(value)
    found = [(lid, ln, h) for lid, ln in cited for h in _dates(ln.text) if h[0] == want]
    if not found:
        return "not_in_evidence"
    notes = ["ambiguous_date"] if any(h[1] for _, _, h in found) else []
    notes += ["two_digit_year"] if any(h[2] for _, _, h in found) else []
    hits = [(lid, ln, h[3], h[4]) for lid, ln, h in found]
    return _ok(want, "exact", hits, source, notes=notes)


# B1 / I5: the day/month order of an ambiguous numeric date, from the rest of the document.
_SLASHED = re.compile(r"(?<!\d)(?<!\d[./-])(\d{1,2})([/-])(\d{1,2})\2" + _YEAR + r"(?![/-]\d)")
# A printed payment term: "within 30 days", "Net 30", "30 Tage", "30 jours", "30 dagen".
_TERM = re.compile(
    r"(?i)\b(?:net(?:to)?\s*(\d{1,3})(?![.,]?\d)|(\d{1,3})[\s-]*(?:days?|tage?n?|jours?|dagen))\b"
)
# Date labels (EN / DE / FR / NL). A column layout can print the label on the line above.
_DATE_LABEL = re.compile(
    r"(?i)(?<![^\W\d_])(?:date|dated|datum|due|issued|ship\w*|deliver\w*|order\w*|f[äa]llig\w*"
    r"|lieferung|bestell\w*|leistung\w*|[ée]ch[ée]ance|livr\w*|commande|vervaldatum)(?![^\W\d_])"
)
_DUE_LABEL = re.compile(
    r"(?i)(?<![^\W\d_])(?:due|payable\s+by|f[äa]llig\w*|zahlbar\s+bis|[ée]ch[ée]ance"
    r"|vervaldatum)(?![^\W\d_])"
)
Order = Literal["dmy", "mdy"]
_ORDERS: tuple[Order, Order] = ("dmy", "mdy")


class _Printed(NamedTuple):
    """A "/" or "-" date as printed: its two leading parts, the year, and its format."""

    a: int
    b: int
    year: int
    fmt: tuple[str, int]  # (separator, year digits)


def _slashed(text: str) -> list[_Printed]:
    return [
        _Printed(
            int(m[1]),
            int(m[3]),
            int(m[4]) if len(m[4]) == 4 else 2000 + int(m[4]),
            (m[2], len(m[4])),
        )
        for m in _SLASHED.finditer(text)
    ]


def _as(p: _Printed, order: Order) -> date | None:
    return _date(p.year, p.b, p.a) if order == "dmy" else _date(p.year, p.a, p.b)


def day_month_order(texts: Sequence[str], issue: _Printed) -> Order | None:
    """The reading the rest of the document supports for the ambiguous date `issue` (fix round
    1: only cues that cannot be something else). A cue date is a "/" or "-" date written in
    the issue date's format (same separator and year digits; a phone number "12-34-56" or a
    SKU "05-14-22" is not) on a date-labelled line (label on that line or the one above).
    Cues: (a) such a date with a part over 12 fixes the order; (b) the LABELLED due date is on
    or after the issue date under exactly one reading; (c) a printed payment term of N days
    equals due date minus issue date under exactly one reading. Every cue that fires must
    agree; none, or a contradiction: None."""
    found: list[tuple[_Printed, bool]] = []  # (cue date, is the due date)
    for k, t in enumerate(texts):
        # a label-only line above (no digits; a column layout) labels a date whose own line has
        # no label; "Amount due: $1,250.00" above a delivery date does not
        above = texts[k - 1] if k and not any(c.isdigit() for c in texts[k - 1]) else ""
        near = t if _DATE_LABEL.search(t) else above
        if not _DATE_LABEL.search(near):
            continue
        due = bool(_DUE_LABEL.search(near))
        found += [(p, due) for p in _slashed(t) if p.fmt == issue.fmt and p != issue]
    votes: set[Order] = set()
    if any(p.a > 12 for p, _ in found):
        votes.add("dmy")
    if any(p.b > 12 for p, _ in found):
        votes.add("mdy")
    dues = [p for p, due in found if due and p.a <= 12 and p.b <= 12]
    terms = {int(m[1] or m[2]) for t in texts for m in _TERM.finditer(t)} - {0}
    forward: list[Order] = []
    fits: list[Order] = []
    for o in _ORDERS:
        start = _as(issue, o)
        ends = [d for p in dues if (d := _as(p, o)) is not None]
        if start is None or not ends:
            continue
        if all(d >= start for d in ends):
            forward.append(o)
        if {(d - start).days for d in ends} & terms:
            fits.append(o)
    for cue in (forward, fits):
        if len(cue) == 1:
            votes.add(cue[0])
    return next(iter(votes)) if len(votes) == 1 else None


def printed_issue(g: Grounded, lines: Mapping[str, Line]) -> _Printed | None:
    """The ambiguous printed date the value `g` was grounded on, if any."""
    if not isinstance(g.value, date) or "ambiguous_date" not in g.notes:
        return None
    cited = [lines[str(e["line_id"])].text for e in g.evidence if str(e["line_id"]) in lines]
    return next(
        (
            p
            for t in cited
            for p in _slashed(t)
            if p.a <= 12 and p.b <= 12 and g.value in (_as(p, "dmy"), _as(p, "mdy"))
        ),
        None,
    )


def settle_date(g: Grounded, lines: Mapping[str, Line]) -> Grounded:
    """Confirm an `ambiguous_date` value from the document, never flip it (fix round 1): when the
    document's cues (day_month_order) back the value's reading, `ambiguous_date` becomes
    `date_order_dmy|mdy`; when they back the other reading, the value stays, still ambiguous,
    with the note `date_cue_dmy|mdy` (the caller may take that reading only when the second
    reader read it too, document._Doc.resolve_date). No cue: unchanged."""
    issue = printed_issue(g, lines)
    if issue is None:
        return g
    order = day_month_order([ln.text for ln in lines.values()], issue)
    if order is None:
        return g
    if _as(issue, order) == g.value:
        notes = [n for n in g.notes if n != "ambiguous_date"] + [f"date_order_{order}"]
    else:
        notes = [*g.notes, f"date_cue_{order}"]
    return g.model_copy(update={"notes": notes})


def other_reading(g: Grounded, lines: Mapping[str, Line]) -> date | None:
    """The reading of an ambiguous printed date that the document's cue backs (note
    `date_cue_*`), or None."""
    issue = printed_issue(g, lines)
    cue = next((n.removeprefix("date_cue_") for n in g.notes if n.startswith("date_cue_")), None)
    if issue is None or cue not in _ORDERS:
        return None
    return _as(issue, cue)


def _code_printed(value: str, text: str, m: re.Match[str]) -> bool:
    """The _CODE match m prints ISO code `value`: uppercase as a code is printed; lowercase only
    next to a number ("100 usd"), so that "Try our plan" never grounds TRY."""
    near = text[max(0, m.start() - 2) : m.start()] + text[m.end() : m.end() + 2]
    return m[1] == value or (m[1].upper() == value and any(c.isdigit() for c in near))


# B2, fix round 1: lines that state the document's currency. A statement ("All amounts in
# USD", "Currency: EUR", "Alle Beträge in EUR", "Montants en EUR", "Devise : EUR") or a
# total / amount line printing the code. Never a conversion or payment-option line.
_CUR_STATEMENT = re.compile(
    r"(?i)(?<![^\W\d_])(?:(?:all\s+)?amounts?|(?:alle\s+)?betr[äa]ge|(?:tous\s+les\s+)?montants"
    r"|bedragen)\s+(?:are\s+|sind\s+|sont\s+|zijn\s+)?(?:in|en)\b"
    r"|(?<![^\W\d_])(?:currency|w[äa]hrung|devise|valuta|monnaie)\s*:"
)
_CUR_TOTAL = re.compile(
    r"(?i)(?<![^\W\d_])(?:(?:grand\s+|invoice\s+)?total|amount\s+due|balance\s+due|gesamt\w*"
    r"|summe|endbetrag|rechnungsbetrag|net\s+[àa]\s+payer|montant\s+(?:total|d[ûu]))(?![^\W\d_])"
)
_CUR_NOT = re.compile(
    r"(?i)approx|\brate\b|accept|account|equivalent|convert|exchange|umgerechnet|\bkurs|konto"
    r"|environ|\btaux\b|compte|[ée]quivalent|ca\.\s|≈|~"
)


def code_line(value: str, lines: Mapping[str, Line]) -> str | None:
    """B2: the first line of the document that states ISO code `value` as the document's
    currency (_CUR_STATEMENT, or a total line printing it), or None. A currency the model cited
    by its symbol only is re-grounded on it. Conversion and payment-option lines ("Approx. USD
    910.00", "We also accept USD", "USD account") never count (_CUR_NOT)."""
    prev = ""
    for lid, ln in lines.items():
        # a statement wrapped before its code: "... Alle Beträge in" / "EUR."
        wrapped = (m := _CUR_STATEMENT.search(prev)) is not None and not prev[m.end() :].strip()
        t, prev = (prev + " " + ln.text if wrapped else ln.text), ln.text
        if _CUR_NOT.search(t) or not (_CUR_STATEMENT.search(t) or _CUR_TOTAL.search(t)):
            continue
        if any(_code_printed(value, ln.text, m) for m in _CODE.finditer(ln.text)):
            return lid
    return None


def _ground_currency(
    value: str, raw: str | None, cited: list[tuple[str, Line]], source: str
) -> Grounded | str:
    if value not in _ISO4217:
        return "invalid_value"
    raw_code, _ = normalize_currency(raw) if raw else (None, False)
    if raw_code is not None and raw_code != value:  # raw "$", value "CAD": contradiction
        return "not_in_evidence"
    printed = [
        (lid, ln, m.start(), m.end())
        for lid, ln in cited
        for m in _CODE.finditer(ln.text)
        if _code_printed(value, ln.text, m)
    ]
    if printed:
        return _ok(value, "exact", printed, source)
    syms = [(lid, ln, sym) for lid, ln in cited for sym in _symbols(ln.text)]

    def other_code(text: str, s: int, e: int) -> bool:
        """Another ISO code right at this symbol ("CAD $100", "$100 (CAD)", "$100.00 AUD"):
        the symbol is that currency's. A code further away ("= EUR 115.00") is a conversion.
        """
        before = re.search(r"(?<![A-Za-z])([A-Z]{3})[^\w]{0,4}\Z", text[:s])
        amount = re.match(r"\s?[-\u2212]?(?:" + _NUM.pattern + ")", text[e:])
        after = re.match(
            r"[\s(]*([A-Z]{3})(?![A-Za-z])", text[e + (amount.end() if amount else 0) :]
        )
        return any(m is not None and m[1] in _ISO4217 and m[1] != value for m in (before, after))

    match = [
        (lid, ln, sym)
        for lid, ln, sym in syms
        if sym[0] == value and not (sym[1] and other_code(ln.text, sym[2], sym[3]))
    ]
    if match:
        status: Status = "inferred" if all(sym[1] for _, _, sym in match) else "exact"
        return _ok(value, status, [(lid, ln, s[2], s[3]) for lid, ln, s in match], source)
    if any(sym[0] is None for _, _, sym in syms):
        return "ambiguous_symbol"
    return "not_in_evidence"


# The prompt renders a gap between printed columns as " | " (layout.render_layout_text); a model
# that copies it into a text value gets one space instead (fix round 1). "A|B" as printed stays.
_SEPARATOR = re.compile(r" \| ")


def unpipe(text: str | None) -> str | None:
    return None if text is None else _SEPARATOR.sub(" ", text)


def ground_field(
    name: str, field: StrField | NumField | DateField, lines: Mapping[str, Line], source: str
) -> Grounded:
    if isinstance(field, StrField) and field.value is not None and " | " in field.value:
        field = field.model_copy(update={"value": unpipe(field.value)})
    if field.value is None:
        return Grounded(value=None, status="absent", score=0.0, evidence=[], ocr_conf=0.0,
                        notes=[], rejected=None)  # fmt: skip
    if any(lid not in lines for lid in field.evidence):
        return _fail(field.value, "unknown_line")
    cited = [(lid, lines[lid]) for lid in dict.fromkeys(field.evidence)]
    out: Grounded | str
    if not cited:
        out = "not_in_evidence"
    elif isinstance(field, NumField):
        out = _ground_number(name, field.value, cited, source)
    elif isinstance(field, DateField):
        out = _ground_date(field.value, cited, source)
    elif name == "currency":
        out = _ground_currency(field.value, field.raw_text, cited, source)
    else:
        out = _ground_text(name, field.value, cited, source)
    return _fail(field.value, out) if isinstance(out, str) else out


def ground_line_item(
    item: LineItem, lines: Mapping[str, Line]
) -> tuple[LineItem | None, list[str]]:
    """Ground each cell on the row's cited lines; ungrounded cells become null with a note.

    Returns None (dropped, noted "item_dropped") unless description or amount grounded:
    never keep a row the page does not show.
    """
    update: dict[str, object] = {}
    notes: list[str] = []
    if item.description is not None and " | " in item.description:
        item = item.model_copy(update={"description": unpipe(item.description)})
    for cell in ("description", "quantity", "unit_price", "amount"):
        v = getattr(item, cell)
        f: StrField | NumField
        if cell == "description":
            f = StrField(raw_text=v, evidence=item.evidence, value=v)
        else:
            f = NumField(
                raw_text=None, evidence=item.evidence, value=None if v is None else float(v)
            )
        g = ground_field(cell, f, lines, "ocr")
        if g.rejected is not None:
            update[cell] = None
            notes.append(f"{cell}:ungrounded:{g.rejected['reason']}")
        elif cell != "description":
            update[cell] = g.value  # Decimal as grounded, never the model's float
    out = item.model_copy(update=update)
    if out.description is None and out.amount is None:
        return None, [*notes, "item_dropped"]
    return out, notes
