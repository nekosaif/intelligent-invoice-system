"""Smart mode (spec §10): the LLM turns a free-text query into filters plus a semantic query."""

from datetime import date

from docintel.ai.prompts import load_prompt
from docintel.ai.provider import LLMProvider
from docintel.ai.schema import ParsedQuery
from docintel.pipeline.layout import wrap_document


def validate(p: ParsedQuery) -> ParsedQuery:
    """Schema-valid is not sensible: an inverted range is dropped as a pair (the user sees
    which chips are missing), blanks become null, and a currency must look like ISO 4217."""
    upd: dict[str, object] = {}
    if p.date_from and p.date_to and p.date_from > p.date_to:
        upd |= {"date_from": None, "date_to": None}
    if p.min_total is not None and p.max_total is not None and p.min_total > p.max_total:
        upd |= {"min_total": None, "max_total": None}
    for k in ("semantic_query", "supplier"):
        v: str | None = getattr(p, k)
        upd[k] = (v or "").strip() or None
    c = (p.currency or "").strip().upper()
    upd["currency"] = c if len(c) == 3 and c.isascii() and c.isalpha() else None
    return p.model_copy(update=upd)


async def parse_query(q: str, llm: LLMProvider, today: date) -> ParsedQuery:
    # The filter names reach the model through the ParsedQuery schema; the prompt defines them.
    r = await llm.complete(
        stage="query",
        system=load_prompt("query")[0],
        text=f"today: {today.isoformat()}\n{wrap_document(q)}",
        schema=ParsedQuery,
    )
    return validate(r.parsed)
