# Search

Status: built and tested. The search API (`GET /api/v1/search`), the search screen and smart mode work. The worker indexes each invoice when extraction persists it, and again when a reviewer corrects it. The worker registers the `query` queue at start (`register_queues` in `pipeline/workflows.py`), so smart mode parses queries there. If the worker does not answer within 10 seconds, search falls back to hybrid.

## What it does for you

One search box finds invoices by invoice number, supplier, words on the page, or meaning, which is meant to find invoices that describe the same thing in other words. Filters narrow by supplier, date range, total range, currency and review status. Each hit says how it matched: exact invoice number, keyword, meaning, or both.

| Mode | Uses |
|---|---|
| `hybrid` (default) | keyword and meaning together |
| `keyword` | BM25 full-text ranking plus near matches on invoice numbers and supplier names |
| `semantic` | embeddings only |
| `smart` | an LLM turns a sentence ("Acme invoices over 1000 euros from last March") into filters plus a meaning query, shown as chips you can remove |

## How it works

Each invoice has a search document: supplier, customer, invoice number, every line-item description, and the first 2000 characters of its first page. That text gets a BM25 index (the `pg_textsearch` extension) and a 1024-dimension embedding from Qwen3-Embedding-0.6B, served by Hugging Face Text Embeddings Inference on CPU and stored as a `halfvec` with an HNSW index. Re-indexing an unchanged text with a current embedding does nothing. If the embedding service fails, the text is kept, so keyword search still works, and the embedding stays empty for a later retry.

A query runs up to three ranked lists ("legs"), each returning at most 50 invoices, with every filter applied inside each leg:

1. BM25 over the search text.
2. Trigram similarity of at least 0.6 on the normalized invoice number or supplier name, for near identifiers and misspelled names.
3. Cosine distance between the query embedding and the invoice embeddings. Queries carry a short instruction prefix, as the embedding model expects; documents are embedded bare.

The lists are merged by reciprocal rank fusion (each list adds 1 / (60 + rank)). An invoice whose normalized number equals the query exactly is put first in every mode. With no query text and only filters, the result is a plain listing, newest first.

The API waits at most 5 seconds for the query embedding. In hybrid mode, a slow or failed embedding service drops the meaning leg and keyword results still come back; in semantic mode it returns 503.

The API itself never calls a language model; the worker parses smart queries. The API stores the query in a `search_requests` row, starts the worker's `parse_search_request` workflow with only the row's ID, and checks the row every 0.1 seconds for up to 10 seconds. The worker reads the row, asks the configured model (the `query` prompt and `LLM_MODEL_QUERY`) and writes the parsed filters back; the API reads them and deletes the row. The workflow runs on its own queue, `query`: one parse at a time across all workers, at most 30 a minute, so smart search cannot crowd out extraction for long.

Smart mode is limited to 10 parses per user per minute. When it is over that limit, when the parse fails, or when the worker does not answer within 10 seconds, the search runs as plain hybrid and the response says `smart_limited: true`. A parse that returns impossible values (a date range backwards, a currency that is not three letters) is cleaned up or ignored in the same way.

## Privacy

Query text travels only as bound SQL parameters and is never logged: the access log drops the query string from every logged path. In smart mode it is stored only in the `search_requests` row, never in the workflow's arguments, results or errors (the workflow engine keeps those in its own tables); the API deletes the row when it has its answer or gives up, and `docintel.cli retention` purges any row older than an hour. In cloud mode the query text goes to Claude. The API reaches the embedding service over its own internal network (`search`), which joins only `api` and `embed`, so the API has no route to the LLM or OCR servers.

## Limits and caveats

- `total` in the response is the number of ranked candidates (at most 50 per leg, merged), not a count of every match.
- At the 0.6 trigram threshold, `INV1001` and `INV1002` match each other, so numbers one digit apart appear as keyword hits. This is on purpose, for near-identifier recall.
- The embedding model truncates inputs over 4096 tokens.
- Smart mode adds the worker's queue wait and one model call to the search; a busy `query` queue shows up as `smart_limited`.

## Where the code lives

- `services/core/src/docintel/search/query.py`: the legs, fusion, filters and smart-mode merge.
- `services/core/src/docintel/search/embed.py`: the search text and `index_invoice`.
- `services/core/src/docintel/search/smart.py` and `ai/prompts/query.v1.md`: query parsing.
- `services/core/src/docintel/api/search.py`: the route, role check, smart-mode rate limit and the round trip to the worker.
- `services/core/src/docintel/search/requests.py`: the worker's `parse_search_request` workflow and the `query` queue.
- `services/core/src/docintel/clients/embed.py` and the `embed` service in `compose.yaml`.
- `web/src/app/search/`.

## How it is tested

- `services/core/tests/integration/test_search.py`: every mode against a real Postgres with the BM25, HNSW and trigram indexes, filters inside each leg, exact-number ranking, embedding failures, smart-mode fallbacks and the rate limit.
- `services/core/tests/integration/test_smart_search.py`: the round trip through DBOS with a fake model, the fallback on failure and on timeout (the row is deleted, a late answer writes nothing), the queue settings, and a check that the query text reaches neither DBOS's tables nor the logs.
- `services/core/tests/unit/test_search_pure.py`: fusion, parameter validation and smart-mode clean-up.
- `web/src/app/search/__tests__/chips.test.tsx`: the filter chips.
