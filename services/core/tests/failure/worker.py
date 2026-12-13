"""The real worker entrypoint (`docintel.pipeline.workflows.main`) for the failure scenarios,
run as a subprocess (`python -m tests.failure.worker`) so a test can SIGKILL it, restart it, and
take the database away under it. Three things differ from production:

- The LLM is the real LocalProvider talking to a fake vLLM (an httpx MockTransport), so its
  retry, invalid-JSON and timeout handling run for real. The fake reads the document like a
  perfect reader (`answer`). Markers in the document text script failures until the test
  "heals" that invoice by creating `$FAILURE_CONTROL/healed-<invoice number>`:
    LLM-TIMEOUT  every call times out (httpx ReadTimeout)
    LLM-REFUSE   every call is refused (LLMRefused: vLLM itself never refuses)
    LLM-BADJSON  the first two extraction answers are not JSON, later ones are
- Every parser request is appended to `$FAILURE_PARSER_LOG` ("METHOD /path?query").
- `stages.RETRY_BASE_S` comes from `$FAILURE_RETRY_BASE_S` (production: 2 s).
"""

import json
import os
import re
from collections import Counter
from pathlib import Path
from typing import Any

import httpx2
from pydantic import BaseModel

from docintel.ai.local import LocalProvider
from docintel.ai.provider import LLMRefused, LLMResult, Stage
from docintel.ai.schema import (
    HeaderFields,
    InvoiceExtraction,
    PairVerdict,
    SheetColumns,
    SheetMapping,
)
from docintel.clients import parser as parser_client
from docintel.config import get_settings
from docintel.pipeline import document, stages, workflows

CONTROL = Path(os.environ.get("FAILURE_CONTROL", "/nonexistent"))
PARSER_LOG = os.environ.get("FAILURE_PARSER_LOG")
_ROW = re.compile(r"^\[(p\d+l\d+)\] (.*)$", re.M)
_NUMBER = re.compile(r"Invoice No:?\s*(\S+)")
_DATE = re.compile(r"Date:?\s*(\d{4}-\d{2}-\d{2})")
_BILL = re.compile(r"Bill to:?\s*(.+)$")
_TOTAL = re.compile(r"Total due:?\s*([\d,]+\.\d\d)\s*([A-Z]{3})?")
_bad_json: Counter[str] = Counter()


def _field(rows: dict[str, str], pattern: re.Pattern[str], group: int = 1) -> dict[str, Any]:
    for lid, row in rows.items():
        if (m := pattern.search(row)) and m.group(group):
            return {"raw_text": m.group(group).strip(), "evidence": [lid], "value": m.group(group)}
    return {"raw_text": None, "evidence": [], "value": None}


def answer(schema: str, text: str) -> BaseModel:
    """What a careful reader returns for these pages: the header fields of the invoice layout
    these tests print (supplier on the first line, then `Invoice No:`, `Date:`, `Bill to:`,
    `Total due: 123.45 EUR`), null where a line is missing, no line items."""
    if schema == "PairVerdict":
        return PairVerdict(same_document=True, reason="continues")
    if schema == "SheetMapping":
        cols = SheetColumns.model_validate(dict.fromkeys(SheetColumns.model_fields))
        return SheetMapping(kind="other", header_row=None, columns=cols)
    rows = dict(_ROW.findall(text))
    first = next(iter(rows.items()), None)
    total = _field(rows, _TOTAL)
    if total["value"] is not None:
        total["value"] = float(total["value"].replace(",", ""))
    currency = _field(rows, _TOTAL, 2)
    fields = HeaderFields.model_validate(
        {
            "invoice_number": _field(rows, _NUMBER),
            "invoice_date": _field(rows, _DATE),
            "supplier_name": {"raw_text": first[1], "evidence": [first[0]], "value": first[1]}
            if first and _NUMBER.search(text)
            else {"raw_text": None, "evidence": [], "value": None},
            "customer_name": _field(rows, _BILL),
            "subtotal": {"raw_text": None, "evidence": [], "value": None},
            "tax": {"raw_text": None, "evidence": [], "value": None},
            "total": total,
            "currency": currency,
        }
    )
    if schema == "HeaderFields":
        return fields
    kind = "invoice" if fields.invoice_number.value else "other"
    return InvoiceExtraction(document_type=kind, fields=fields, line_items=[])


def _healed(text: str) -> bool:
    m = _NUMBER.search(text)
    return m is not None and (CONTROL / f"healed-{m.group(1)}").exists()


def fake_vllm(request: httpx2.Request) -> httpx2.Response:
    body = json.loads(request.content)
    schema = body["response_format"]["json_schema"]["name"]
    text = body["messages"][-1]["content"][-1]["text"]
    if "LLM-TIMEOUT" in text and not _healed(text):
        raise httpx2.ReadTimeout("fake vLLM timed out", request=request)
    content = answer(schema, text).model_dump_json()
    if "LLM-BADJSON" in text and schema == "InvoiceExtraction":
        m = _NUMBER.search(text)
        key = m.group(1) if m else ""
        _bad_json[key] += 1
        if _bad_json[key] <= 2:
            content = '{"document_type": "invoice", "fields": {'  # cut off: not JSON
    return httpx2.Response(
        200,
        json={
            "model": "fake-vllm",
            "choices": [{"finish_reason": "stop", "message": {"content": content}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20},
        },
    )


class ScriptedLLM:
    name = "local"

    def __init__(self) -> None:
        self.inner = LocalProvider(get_settings(), transport=httpx2.MockTransport(fake_vllm))

    async def complete(self, *, stage: Stage, text: str, **kw: Any) -> LLMResult[Any]:
        if "LLM-REFUSE" in text and not _healed(text):
            raise LLMRefused()
        return await self.inner.complete(stage=stage, text=text, **kw)


class LoggingTransport(httpx2.AsyncBaseTransport):
    """Real HTTP to the parser, one line per request in PARSER_LOG."""

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        assert PARSER_LOG
        with open(PARSER_LOG, "a") as log:
            log.write(f"{request.method} {request.url.path}?{request.url.query.decode()}\n")
        async with httpx2.AsyncHTTPTransport() as real:
            r = await real.handle_async_request(request)
            content = await r.aread()
        drop = ("content-encoding", "content-length", "transfer-encoding")
        headers = [(k, v) for k, v in r.headers.items() if k.lower() not in drop]
        return httpx2.Response(r.status_code, headers=headers, content=content)


def main() -> None:
    document.LLM = ScriptedLLM()
    stages.RETRY_BASE_S = float(os.environ.get("FAILURE_RETRY_BASE_S", "0.05"))
    if PARSER_LOG:
        parser_client.TRANSPORT = LoggingTransport()
    workflows.main()


if __name__ == "__main__":
    main()
