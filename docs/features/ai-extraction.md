# AI extraction

Status: built. The worker extracts every document after splitting (stage `extract` of workflow `process_document`, queue `llm`) and the later stages turn the answer into a stored invoice.

## What it does for you

For each document the system returns the same structured record: document type (invoice, receipt, credit note or other), invoice number, invoice date, supplier, customer, subtotal, tax, total, currency, and the line items (description, quantity, unit price, amount). Every value carries the text it was read from and the IDs of the printed lines it came from, so a person can see exactly where on the page it is. When the model cannot find a value, the field is left null.

You can run it on Claude in the cloud or entirely on a local GPU, with the same prompts, schema and checks either way.

## How it works

The extractor builds the prompt from the page lines, not from raw PDF text:

```
<document>
[p1l1] ACME Supplies GmbH | INVOICE
[p1l4] Invoice No: INV-1001 | Date: 03.04.2026
[p1l12] Consulting hour 773 | 5 | 715.61 | 3,578.05
...
--- page 2 ---
[p2l1] ...
</document>
```

Every gap of three or more spaces between printed columns is rendered as ` | `, and the prompts say so. Before, long rows had their gaps squeezed to two spaces, and the model read a description's trailing number as the quantity ("Consulting hour 773  5  715.61" gave quantity 773, unit price 5). On 12 line-heavy dev invoices (720 rows, local model, read-only probe) the share of rows with quantity, unit price and amount all right was 0.18 with squeezed gaps, 0.66 with gaps kept at 4 spaces, and 1.00 (720 of 720) with the separator, at about the same token count (+0.5 %). A row still over 160 characters is cut, and line IDs are never cut. Text that looks like the `<document>` delimiter is defused, and control characters that could start a fake row are replaced, so a document cannot close its own block or forge line IDs.

Page images can go along with the text, for layout only (`EXTRACT_SEND_IMAGES`: `always`, `ocr_pages` or `never`; up to 8 images per call, 4 on the local model). The prompt says every value must come from the numbered rows.

The model answers in a strict JSON schema. Every key is required and nullable, and each field lists `raw_text`, then `evidence`, then `value`, so the model quotes before it answers. The schema has no minimum item counts, because minimums push models to pad lists. The model is never asked for its own confidence; confidence comes from checks done in code (see `grounding-and-confidence.md`).

Long documents:

- Up to `EXTRACT_SINGLE_CALL_PAGES` pages (6) and about 40 item rows: one call.
- Longer: one header call on the first two and last two pages, then line-item calls on chunks of up to 4 pages and 40 item rows each. Chunks run in parallel. Items are merged in page and line order and de-duplicated by their evidence. Totals come from the last part, so a page subtotal or carried-forward figure cannot replace the invoice total.

When a call does not fit the model's context, only that call is degraded: it is retried without images, then split in halves down to one page, then cut to the page's first lines. A refused or invalid line-item call drops that chunk and leaves a note; only a failed header call fails the document. Every degradation is recorded as a note that holds page numbers and error codes only.

In the worker, the extraction is stored in `extraction_runs` (the merged answer, the notes, and the summed token usage and cost of every call) before grounding starts, so a retry of a later stage does not pay for it again. The second read and repair calls get their own rows, and so does every other call class: the segmentation pair verdicts (stage `segment`, on the file's first document), each sheet's column mapping (`map`), repair calls that answered in an attempt that then failed (status `failed`), and smart-search query parses (`query`, a row with no document; migration 0003). `GET /invoices/{id}/history` lists them. A document whose extraction is refused or fails after its retries ends `failed`, and gets an empty invoice in `needs_review` (every field null, note `extraction_refused` or `extraction_failed`) so a reviewer can fill it in by hand; `POST /files/{id}/reprocess` tries it again and keeps whatever the reviewer typed. A document the model classifies as `other` produces no invoice.

## Providers

| | Cloud | Local |
|---|---|---|
| Model | `claude-opus-5-5` | `Qwen/Qwen3.5-9B`, FP8, on vLLM |
| Set with | `LLM_PROVIDER=claude` | `LLM_PROVIDER=local` |
| Structured output | Anthropic structured outputs; on a classifier decline, Anthropic's server-side fallback model answers | vLLM guided decoding with xgrammar, compact JSON, thinking off |
| Cost per call | Computed from token counts and a price table | none recorded |

Each stage (extract, verify, segment, map, query) can use a different model through `LLM_MODEL_<STAGE>`. Retries and rate limits belong to the worker's `llm` queue; the providers raise typed errors (refused, invalid output, context overflow) and transient codes that the worker retries (5 attempts, backoff from 2 s): `llm_timeout` when a call takes too long (an HTTP read, write or pool timeout to vLLM, or the Anthropic SDK's timeout after its own retries), `llm_unavailable` when the server cannot be reached, answers 5xx (vLLM also 429, Claude also 408 and 409) or sends no completion, and `llm_rate_limited` for a Claude 429. A document whose extract call times out on every attempt ends `failed` with `llm_timeout` (its file carries the same code, `completed_with_errors` when other documents of the file succeeded), and gets the empty invoice described above. The only retry inside a provider is one re-ask when the local model returns JSON that does not parse. With `PRIVATE_MODE=true` the settings refuse any provider but `local`.

The local model server was measured with the real prompt and schema on an RTX 4090: at 4 concurrent requests and `--gpu-memory-utilization 0.85` it handled 19 documents per minute with a peak of 21.95 GB of GPU memory (design spec §5). That is a measurement of the model server, not of the full pipeline, and says nothing about accuracy.

## Limits and caveats

- The worker reaches the cloud provider through the `egress` network (the only route out besides Caddy's); private mode removes it. The `anthropic_api_key` secret is mounted on the worker only (an empty file in local mode; the Claude provider reads it).
- A line-item row that wraps across a chunk boundary can come out as two partial items.
- The local model keeps at most 4 images per call; extra images are dropped (the count is not stored).
- Credit-note amounts are kept as printed, not negated. A trailing `CR` is not read as a sign: `Total 100.00 CR` and `100,00 -` (space before the minus) ground positive.
- The supplier is usually the letterhead name; with no letterhead the prompts (extract and the second reader) tell the model to take the issuer named in the footer, remittance or bank block. On the earlier dev run the footer-only template lost the supplier on 13 documents because the model answered null; after the fix, 6 of 15 footer-only documents in the ACC1 probe still have a null supplier.
- A second read or repair that fails on every attempt never fails the document: the second opinion is "not run" and the repaired field stays null with the note `repair_failed` (spec §6).

## Where the code lives

- `services/core/src/docintel/pipeline/extract.py`: chunking, merging and overflow handling.
- `services/core/src/docintel/pipeline/document.py` (`extract`) and `workflows.py` (`process_document`): the worker side.
- `services/core/src/docintel/pipeline/layout.py`: the numbered-line rendering and the `<document>` wrapper.
- `services/core/src/docintel/ai/provider.py`, `claude.py`, `local.py`: the provider interface and the two implementations.
- `services/core/src/docintel/ai/schema.py`: every response model.
- `services/core/src/docintel/ai/prompts/*.vN.md`: the prompts (extract, verify and segment are v2 since the ACC1 round, their v1 files kept so stored runs stay traceable; map_columns and query v1; `PROMPT_VERSIONS` names the live file). Each prompt's version is the first 12 hex characters of its SHA-256.
- `compose.gpu.yaml`: the `vllm-llm` server flags.

## How it is tested

- `services/core/tests/unit/test_extract.py`: single and chunked calls, merging, image selection, every overflow path and dropped chunks, with a scripted fake LLM.
- `services/core/tests/unit/test_provider.py`: both providers against fake HTTP servers, including refusals, truncation, fallback responses, cost and token estimates.
- `services/core/tests/unit/test_schema_prompts.py`: the schema rules (all keys required, no minimum counts, no `$defs` sent to the local model) and the prompt files.
- `services/core/tests/integration/test_pipeline.py`: three invoices in one PDF end to end with a fake model that answers from the ground truth; a refused document, its empty invoice and its reprocess.
- Tests marked `live` (paid API) and `gpu` (model servers) are excluded from the default run.
