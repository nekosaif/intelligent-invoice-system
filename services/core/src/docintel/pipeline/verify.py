"""Second reader and targeted repair (spec §7.2, §7.4).

The second reader re-reads the eight header fields from the text alone (stage "verify"); its
answers only feed `confidence.agree`, never replace values. Repair re-asks the extract prompt
for one failing field at a time; blanket critique loops are not used (spec §7.4).

LLM failures (refused, invalid output, context overflow) never fail the document: the second
read returns None (agreement then "not run") and a failed repair keeps the old value. Other
errors propagate (from `repair` wrapped in an ExceptionGroup by its TaskGroup, as in segment.py).
"""

import asyncio
from collections.abc import Mapping, Sequence
from typing import Any

from docintel.ai.prompts import load_prompt
from docintel.ai.provider import (
    LLMContextOverflow,
    LLMInvalidOutput,
    LLMProvider,
    LLMRefused,
    LLMResult,
)
from docintel.ai.schema import DateField, HeaderFields, NumField, SecondRead, StrField
from docintel.config import get_settings
from docintel.pipeline.ground import Grounded, ground_field
from docintel.pipeline.layout import render_layout_text, wrap_document
from docintel.types import Line, PageText

MAX_REPAIRS = 3
# Repair priority: spec §8 error-level missing fields first, then warning-level ones.
_PRIORITY = ("invoice_number", "invoice_date", "supplier_name", "total", "currency",
             "customer_name", "subtotal", "tax")  # fmt: skip
_AMOUNTS = {"subtotal", "tax", "total"}
_LLM_FAILED = (LLMRefused, LLMInvalidOutput, LLMContextOverflow)
_FIELD_MODEL: dict[str, type[StrField] | type[NumField] | type[DateField]] = {
    name: info.annotation  # type: ignore[misc]
    for name, info in HeaderFields.model_fields.items()
}


async def second_read(
    pages: Sequence[PageText], llm: LLMProvider
) -> tuple[HeaderFields, LLMResult[SecondRead]] | None:
    """Independent text-only read of the header fields; None when the call fails. The answer is
    a SecondRead (document_type first, see ai/schema.py); its fields are returned."""
    try:
        res = await llm.complete(
            stage="verify",
            system=load_prompt("verify")[0],
            text=wrap_document(render_layout_text(pages)),
            schema=SecondRead,
            expected_items=len(_FIELD_MODEL),
        )
    except _LLM_FAILED:
        return None
    return res.parsed.fields, res


def repair_candidates(
    grounded: Mapping[str, Grounded], arith: Mapping[str, bool | None]
) -> list[str]:
    """Header fields worth one re-ask: ungrounded values, or amounts failing arithmetic."""
    return [
        name
        for name in _PRIORITY
        if (g := grounded.get(name)) is not None
        and (g.status == "ungrounded" or (name in _AMOUNTS and arith.get(name) is False))
    ]


async def repair(
    failing: Sequence[str],
    pages: Sequence[PageText],
    lines: Mapping[str, Line],
    llm: LLMProvider,
    concurrency: int | None = None,
) -> tuple[dict[str, StrField | NumField | DateField], list[LLMResult[Any]]]:
    """Re-ask each failing header field once (at most MAX_REPAIRS per document, error-level
    fields first, never line items). Returns the re-asked fields whose new value grounds (the
    caller replaces those) and every successful call's LLMResult, grounded or not: all cost.
    """
    names = [n for n in _PRIORITY if n in failing][:MAX_REPAIRS]
    results: list[LLMResult[Any]] = []
    if not names:
        return {}, results
    system = load_prompt("extract")[0]
    document = wrap_document(render_layout_text(pages))
    source = {ln.id: p.source for p in pages for ln in p.lines}
    sem = asyncio.Semaphore(concurrency or get_settings().LLM_CONCURRENCY)

    async def ask(name: str) -> StrField | NumField | DateField | None:
        instruction = (
            f"Return only the `{name}` field, as one field object with the keys raw_text, "
            "evidence and value, under the rules above."
        )
        try:
            async with sem:
                res = await llm.complete(
                    stage="extract",
                    system=system,
                    text=f"{document}\n\n{instruction}",
                    schema=_FIELD_MODEL[name],
                    expected_items=1,
                )
        except _LLM_FAILED:
            return None
        results.append(res)
        field = res.parsed
        src = source.get(field.evidence[0], "ocr") if field.evidence else "ocr"
        return field if ground_field(name, field, lines, src).value is not None else None

    async with asyncio.TaskGroup() as tg:
        tasks = {name: tg.create_task(ask(name)) for name in names}
    return {name: f for name, t in tasks.items() if (f := t.result()) is not None}, results
