# Gate part 2 report (R33 / R21): real prompt + schema through LocalProvider

Qwen3.5-9B, online FP8 (R19), vLLM 0.35.0, RTX 4090 24 GB. Runs went through the real `extract` prompt, the real
`InvoiceExtraction` schema and Task 10's `LocalProvider`. Inputs were 40 synth DEV documents and 30 CORD v2
VALIDATION receipts (never test). No product code was changed.

Probe: `scripts/probes/gate2.py` (prep / run / score / cells). Its docstring covers input preparation. Helpers:
`scripts/probes/g2watch.sh` (idle watchdog) and `scripts/probes/g2next.sh` (server swap: stop, start, wait for
`/health`; used for the on → off swap, the 0.85 start was done inline). Raw per-document records, including every raw response, are in `gate2-raw/<label>/`.
Scored metrics are in `gate2-raw/summary.json`. GPU memory was sampled every 0.5 s into `gate2-raw/gpumem.log`, and
the 0.85 server log is in `gate2-raw/g2-llm-085.log`. Copies of the `/tmp` run logs and scripts cited below
(`g2runs-{on,off,085}.log`, `g2serve.sh`, `g2runs.sh`, `g2schema.json`, `g2score.txt`, `g2cells.txt`) are in `gate2-raw/`.

## Bottom line

- **Recommended: variant C (whitespace flag ON + `pattern` constraints), concurrency 4 at `--gpu-memory-utilization 0.85` when the LLM runs alone.**
- **Bar met.** First-attempt valid complete JSON was 100 % for B and C at every concurrency: C 280/280 calls, B 140/140.
- **Accuracy is not degraded.** C equals B exactly at concurrency 1, with 70/70 byte-identical first outputs.
- **Accuracy at the recommended concurrency 4 (C):** synth mean .934, CORD mean .696. At concurrency 1 the figures are .943 and .696.
- **Variant A (flag OFF) fails the bar.** It got 65/70 (92.9 %); on synth alone 35/40 (87.5 %). All 5 failures hit `finish_reason=length` on 60-item invoices (see §3).
- **Throughput at C, concurrency 4:** 19.24 docs/min, which is 3.12 s per document of wall time over this mix. Peak GPU use was 21,951 MiB, leaving 2,613 MiB free.
- **CORD dot-thousands.** Header money fields 1000× below truth: 17 in B/C at concurrency 1 (15–20 across C runs, 12 in A). Grounding rejected all of them except one, and that one was an OCR artefact.
  - **Line-item cells:** grounding nulls every 1000× `amount` but never nulls a 1000× `unit_price`. At concurrency 1, 6 of the 10 such unit prices reach the output; the other 4 sit in rows dropped for other reasons. That is a gap in grounding.

## 1. Exact commands

Prep was done by the previous agent (`prep-cord`, `prep-ocr`, `prep-text` as in the gate2.py docstring). The outputs
are in `gate2-raw/prep/`.

```bash
# server (/tmp/g2serve.sh <name> <gpu_util> <disable_any_whitespace>)
docker run -d --name "$1" --gpus all -p 127.0.0.1:58001:8000 \
  -v $HOME/.cache/huggingface/hub:/hf/hub:ro -e HF_HOME=/hf -e HF_HUB_OFFLINE=1 -e HOME=/tmp -e USER=vllm \
  --user 10001:10001 --read-only --tmpfs /tmp:size=4g,exec --shm-size 2g --memory 28g --pids-limit 1024 \
  --cap-drop ALL --security-opt no-new-privileges:true \
  vllm/vllm-openai:v0.35.0@sha256:626d4b152473e627bf5e90e91e4e37a654e9e3701c27926e89acec55a6cc3c56 \
  Qwen/Qwen3.5-9B --revision c202236235762e1c871ad0ccb60c8ee5ba337b9a --served-model-name Qwen/Qwen3.5-9B \
  --quantization fp8 --max-model-len 32768 --max-num-seqs 16 --gpu-memory-utilization "$2" \
  --reasoning-parser qwen3 --limit-mm-per-prompt '{"image":4,"video":0}' \
  --structured-outputs-config "{\"backend\":\"xgrammar\",\"disable_any_whitespace\":$3}" \
  --host 0.0.0.0 --port 8000

bash /tmp/g2serve.sh g2-llm-on  0.62 true    # B, C at c1/c2  (previous agent)
bash /tmp/g2serve.sh g2-llm-off 0.62 false   # A              (engine log: disable_any_whitespace=False)
bash /tmp/g2serve.sh g2-llm-085 0.85 true    # C at c3/c4

# runs (/tmp/g2runs.sh label:variant:conc ...), each = gate2.py run <label> <variant> <conc>
bash /tmp/g2runs.sh B-c1:B:1 C-c1:C:1 B-c2:B:2 C-c2:C:2   # log /tmp/g2runs-on.log
bash /tmp/g2runs.sh A-c1:A:1                               # log /tmp/g2runs-off.log
bash /tmp/g2runs.sh C-c3:C:3 C-c4:C:4                      # log /tmp/g2runs-085.log

# scoring
env -u PYTHONPATH PYTHONPATH=. eval/.venv/bin/python scripts/probes/gate2.py score            # -> summary.json
env -u PYTHONPATH PYTHONPATH=services/core/src services/core/.venv/bin/python scripts/probes/gate2.py cells
```

**Resume note.** The previous agent's queue (`B-c1 C-c1 B-c2 C-c2`) was still alive when I took over, with C-c1 at
doc 35/70. I let it finish rather than start a second copy, so C-c1 is a single uninterrupted 70-document run. No
document hung; the 180 s idle watchdog never fired.

**Variants.**

| Variant | Server whitespace flag | Schema sent to vLLM | Client |
|---|---|---|---|
| A | `disable_any_whitespace` false | real schema | identical |
| B | `disable_any_whitespace` true | real schema | identical |
| C | `disable_any_whitespace` true | real schema plus two probe-only patterns | identical |

C's two patterns are `NumField.raw_text` (string branch) `^[^0-9]*[0-9].*$` and every `evidence` item
`^p[0-9]+l[0-9]+$` (`/tmp/g2schema.json`).

**Scoring.**
- Per-field accuracy uses `eval.metrics.classify`, counting "correct" or "correct_null". Synth is scored on 8 header fields and CORD on subtotal/tax/total.
- Line items use `match_line_items` micro P/R/F1.
- "mean" = mean of the header-field accuracies and the line-item F1.
- Grounded rate = share of non-absent header fields whose `ground_field` status is exact, fuzzy or inferred.
- Items kept = share of rows kept by `ground_line_item`.
- First-attempt valid = the first raw response has `finish_reason=stop` and passes `InvoiceExtraction.model_validate_json`. The response is recorded at the transport, before LocalProvider's retry.
- Junk = a string with no alphanumeric character, a money `raw_text` with no digit, or an evidence item that is not a line ID of this document.

## 2. Results per dataset × variant

Header-field accuracy columns. Synth uses: inv_no, date, supplier, customer, subtotal, tax, total, currency. CORD
uses subtotal, tax and total.

| Run | Data | Var | Conc | n | 1st-attempt valid | Header field accuracy | Items F1 | Item count ok | **Mean** | Grounded (n) | Items kept | Latency p50 / p95 s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A-c1 | synth | A | 1 | 40 | **35/40 (87.5 %)**, 5× length | .875 .775 .825 .775 .825 .850 .875 .875 | .599 | .850 | **.808** | .943 (279) | .952 | 11.2 / 58.9 |
| B-c1 | synth | B | 1 | 40 | 40/40 (100 %) | 1.00 .875 .900 .925 .950 .975 1.00 1.00 | .860 | .975 | **.943** | .918 (317) | .956 | 6.8 / 37.8 |
| C-c1 | synth | C | 1 | 40 | 40/40 (100 %) | 1.00 .875 .900 .925 .950 .975 1.00 1.00 | .860 | .975 | **.943** | .918 (317) | .956 | 6.8 / 37.8 |
| B-c2 | synth | B | 2 | 40 | 40/40 (100 %) | 1.00 .875 .900 .925 .975 .975 1.00 1.00 | .808 | .950 | .940 | .921 (316) | .940 | 7.1 / 40.2 |
| C-c2 | synth | C | 2 | 40 | 40/40 (100 %) | 1.00 .875 .900 .925 .975 .975 1.00 1.00 | .809 | .975 | .940 | .921 (316) | .940 | 7.1 / 40.0 |
| C-c3 | synth | C | 3 | 40 | 40/40 (100 %) | 1.00 .875 .850 .875 .950 .975 1.00 1.00 | .803 | .975 | .925 | .918 (317) | .941 | 7.5 / 42.1 |
| C-c4 | synth | C | 4 | 40 | 40/40 (100 %) | 1.00 .875 .875 .925 .950 .975 1.00 1.00 | .805 | .975 | .934 | .918 (317) | .941 | 7.8 / 44.0 |
| A-c1 | CORD | A | 1 | 30 | 30/30 (100 %) | .667 .767 .733 | .637 | .833 | **.701** | .785 (65) | .969 | 6.0 / 9.2 |
| B-c1 | CORD | B | 1 | 30 | 30/30 (100 %) | .767 .733 .700 | .582 | .800 | **.696** | .667 (57) | .938 | 3.6 / 5.7 |
| C-c1 | CORD | C | 1 | 30 | 30/30 (100 %) | .767 .733 .700 | .582 | .800 | **.696** | .667 (57) | .938 | 3.5 / 5.7 |
| B-c2 | CORD | B | 2 | 30 | 30/30 (100 %) | .733 .700 .700 | .582 | .800 | .679 | .661 (59) | .922 | 3.9 / 8.0 |
| C-c2 | CORD | C | 2 | 30 | 30/30 (100 %) | .733 .700 .700 | .582 | .800 | .679 | .661 (59) | .922 | 3.9 / 8.0 |
| C-c3 | CORD | C | 3 | 30 | 30/30 (100 %) | .800 .733 .733 | .612 | .800 | .720 | .696 (56) | .938 | 4.1 / 8.3 |
| C-c4 | CORD | C | 4 | 30 | 30/30 (100 %) | .767 .700 .733 | .582 | .800 | .696 | .684 (57) | .938 | 4.7 / 8.6 |

Run-level throughput is over the mixed 70-document set:

| Run | Wall s | Docs/min | Wall s per doc | Mean output tokens (synth / CORD) |
|---|---|---|---|---|
| A-c1 | 1164.6 | 3.61 | 16.6 | 1355 / 461 |
| B-c1 | 737.5 | 5.70 | 10.5 | 1191 / 269 |
| C-c1 | 736.6 | 5.70 | 10.5 | 1191 / 269 |
| B-c2 | 397.9 | 10.55 | 5.7 | 1218 / 270 |
| C-c2 | 397.8 | 10.56 | 5.7 | 1217 / 271 |
| C-c3 | 278.8 | 15.06 | 4.0 | 1210 / 269 |
| C-c4 | 218.3 | 19.24 | 3.1 | 1208 / 270 |

**Finish reasons (first attempt).**
- Every B and C call returned `stop`.
- A returned `stop` 65 times and `length` 5 times: synth-0027, 0039, 0041, 0118, 0134.
- LocalProvider did not retry any of them: `length` raises LLMInvalidOutput, and those 5 documents got no result. No run had a retry.

**Junk counts by field (final output; identical over all raw posts).**
- A: none.
- Every B and C run: exactly one document, synth-0023.
  - Counts: `{invoice_number, invoice_date, supplier_name, customer_name, subtotal, tax, total, currency}.evidence` 1 each, plus `line_items.evidence` 3.
  - The model cited `p2l14` for every field and every item of a 1-page, 17-line text-layer document. That ID is well formed but does not exist. All values were correct, but grounding rejected all 8 fields (`unknown_line`) and dropped all 3 items.
  - The C `pattern` cannot catch this, because the ID is well formed.
- **No `","` (or any non-alphanumeric) value appeared in any slot of any run** (490 calls on real documents, 420 with the flag). R33's question "which field produced `,`" therefore has no answer on real documents. The `","` mode remains a part-1, synthetic-probe finding: the `amount` slot under the flag.

**C vs B.**
- At concurrency 1 all 70 first outputs are byte-identical. The `pattern`s never had to bind.
- At concurrency 2, 61/70 are identical, and scores match to 3 decimals except item F1 .808 vs .809. The 9 differences are batching nondeterminism, not the patterns.

**A vs B/C beyond the length failures.**
- On the 35 synth documents A completed: header accuracy .954 (A) vs .950 (B-c1), and item F1 .757 vs .844. The item-F1 gap is the batching-type swing described below.
- CORD: header accuracy .722 vs .733, item F1 .637 vs .582, 12 vs 17 dot-thousands errors.
- At n = 30–35 these are within noise. Neither direction is established. A costs 1.6× the wall time because pretty-printed JSON doubles CORD output tokens (461 vs 269).

**Noise level.**
- Micro item F1 on synth is dominated by 60-item documents scored all-or-nothing. Example: on synth-0263, B-c1 got 60/60 and B-c2 got 0/60 with identical settings.
- The cause is that in one stacked-layout template the model sometimes folds the detail line (`Qty 3 × 15.00`) into `description`, which fails the 0.8 description similarity.
- synth-0263 is 60/60 only in B-c1/C-c1 (one sample, since they are byte-identical). It is 0/60 in A-c1, B-c2, C-c2, C-c3 and C-c4.
- So every concurrent run scores synth item F1 of about .80 (.803–.809), and c1's .860 is the outlier: one 60-item document going right once.
- Treat the c1 vs c2–c4 gap (item F1 about −0.05, synth mean −0.003 to −0.018) as a single-document flip, not as evidence either way about concurrency. Header-field accuracy is flat across c1–c4 to within 1–2 documents.
- Stable failures in every variant:
  - synth-0047 (0/60 items, same stacked template).
  - synth-0092: a 6-item credit note with negative quantities; every variant returns 0 items.
  - synth-0065 (0/3).

## 3. Why variant A fails: length, not whitespace runaway

All 5 A failures are pretty-printed (2-space indented, one key per line) JSON. They contain no run of 20 or more
whitespace characters and are cut off while still listing items. Three of the five are shown; synth-0118 and
synth-0134 look the same (57.7 s and 56.5 s, cut off mid-items):

| Doc | Items written before cut-off | Completion tokens | B output tokens for the same doc |
|---|---|---|---|
| synth-0027 | 50 / 60 | 3,760 | 2,729 |
| synth-0039 | 58 / 60 | 4,360 | 2,872 |
| synth-0041 | 56 / 60 | 4,120 | 2,742 |

- Task 10 sizes `max_tokens` from the input line count (R19: about 60 tokens per line + 400). Compact JSON fits in that budget; indented JSON does not.
- So the flag is needed even without the part-1 runaway, unless `max_tokens` grows by about 1.5×.

## 4. Concurrency and GPU fraction (R33)

| Server | Variant | Conc | Docs/min | s/doc (wall) | Synth p50 / p95 s | CORD p50 / p95 s | Peak GPU used (MiB) | Free (MiB) | KV cache | Peak KV use |
|---|---|---|---|---|---|---|---|---|---|---|
| 0.62 | B/C | 1 | 5.70 | 10.5 | 6.8 / 37.8 | 3.5 / 5.7 | 16,403 | 8,161 | not logged (about 1.6 GiB ≈ 44 k tokens, derived) | — |
| 0.62 | B/C | 2 | 10.55 | 5.7 | 7.1 / 40.1 | 3.9 / 8.0 | 16,403 | 8,161 | same | — |
| 0.85 | C | 3 | 15.06 | 4.0 | 7.5 / 42.1 | 4.1 / 8.3 | 21,951 | **2,613** | 7.1 GiB = 197,600 tokens (6.03× a 32 k request) | |
| 0.85 | C | 4 | 19.24 | 3.1 | 7.8 / 44.0 | 4.7 / 8.6 | 21,951 | **2,613** | same | 21.2 % (≈ 42 k tokens) over c3 + c4; 0 preemptions |

- Before the 0.85 start, `nvidia-smi` showed no compute process and 115 MiB used (desktop only). The reader server was off.
- **0.85 is effectively the ceiling for ≥ 2 GB free.**
  - Used memory grows about 2.7 GB after `/health` on both servers: 13.6 → 16.4 GB at 0.62, 19.2 → 22.0 GB at 0.85.
  - The 2,613 MiB free at 0.85 is only about 565 MiB above the 2 GB floor, which is about 0.02 of fraction.
  - No other fraction was run.
- Throughput scales almost linearly: 5.7 → 10.6 → 15.1 → 19.2 docs/min (×1.85, ×2.64, ×3.38 over c1). Per-call p50 latency rises only 15–35 % (synth 6.8 → 7.8 s, CORD 3.5 → 4.7 s). The GPU is far from saturated at concurrency 4.
- Peak KV use at concurrency 4 was about 42 k tokens. That is roughly the derived 0.62 KV capacity (about 44 k tokens, not logged). So concurrency 4 at 0.62 might fit, but would risk preemption on several large multi-page documents at once. I did not test it.
- 0.85 has 4.7× headroom over the measured peak. Concurrency 3 and 4 were only measured at 0.85, so the concurrency step is confounded with the fraction step. The KV figures above show the fraction was not the binding constraint.
- **Per-dataset rate at concurrency 1** (60 / mean latency): B/C synth ≈ 3.9 docs/min (15.4 s), CORD ≈ 15 docs/min (4.0 s); A synth ≈ 2.5, CORD ≈ 9.4.
- **Projection for about 2,500 LLM calls at this mix (57 % synth, of which 12 of 40 multi-page; 43 % receipts):**

| Setting | Projected time |
|---|---|
| C at concurrency 4, 0.85 | ≈ 2.2 h (3.12 s/doc) |
| Concurrency 2 | ≈ 4.0 h |
| Concurrency 1 | ≈ 7.3 h |
| A at concurrency 1 | ≈ 11.5 h |

## 5. CORD dot-thousands ("23.000" read as 23.0)

**Header fields (subtotal/tax/total; 90 slots per run).** These are values exactly 1000× below truth:

| Run | 1000× header values | Raw text with '.' (dot-thousands) | Raw text with ',' | Grounding |
|---|---|---|---|---|
| A-c1 | 12 | 12 | 0 | 12 rejected (ungrounded) |
| B-c1 / C-c1 | 17 | 15 | 2 (cord-0007 `63,636`, `59,500`) | 17 rejected |
| B-c2 / C-c2 | 20 | 15 | 3 (cord-0004 `41,000` ×2, cord-0005 `7,273`) + 2 other (cord-0005 tax `727` → 0.727, total `8,00` → 8.0) | 19 rejected, 1 `exact` |
| C-c3 | 15 | 15 | 0 | 15 rejected |
| C-c4 | 18 | 15 | 1 (cord-0005 `7,273`) + 2 other (cord-0005 `727`, `8,00`) | 17 rejected, 1 `exact` |

- Every rejection reason is `not_in_evidence`.
- The two `exact` cases are both cord-0005 total, `raw_text "8,00"`, value 8.0, truth 8000. The cited OCR line itself reads `8,00`, so this is a reader error that grounding cannot see.
- Examples of the main pattern: cord-0001 total `23.000` → 23.0; cord-0014 subtotal/tax/total `Rp 36.000 / Rp 3.600 / Rp 39.600` → 36.0 / 3.6 / 39.6.
- At concurrency 1, all 17 hits come from 8 of the 30 receipts (cord-0001, 0007, 0010, 0011, 0012, 0014, 0015, 0023). The prompt's thousands rule is not followed for this format.
- The comma variant (`41,000` → 41.0) is rarer and is not batch-stable.

**Line-item cells (`unit_price`/`amount` 1000× below a truth cell of the same receipt; about 120 non-null cells per run).** From `gate2.py cells`:

| Run | unit_price 1000× | nulled by grounding | **still in output** (row kept, cell kept) | amount 1000× | nulled by grounding |
|---|---|---|---|---|---|
| A-c1 | 8 | 0 | **6** | 11 | 11 |
| B-c1 / C-c1 | 10 | 0 | **6** | 14 | 14 |
| B-c2 | 10 | 0 | **5** | 14 | 14 |
| C-c2 | 11 | 0 | **6** | 14 | 14 |
| C-c3 / C-c4 | 10 | 0 | **6** | 13 | 13 |

The remaining 1000× unit prices sit in rows that `ground_line_item` dropped because both description and amount
failed. Example: cord-0014 and cord-0015, where the row cites `@12.000 24.000`-style lines.

- **Grounding gap.** `ground.py` `_ground_number` gives `unit_price` the alternative reading `alt=True` ("1.234" read as 1.234 for unit prices, with exact-precision compare). So `23.000` grounds as 23 and the wrong unit price survives as `exact`. `amount` uses the money path and is rejected.
- Effect: on these Indonesian receipts, about 6 kept rows per run carry unit prices 1000× too small while their amounts are nulled.
- This is a product follow-up, not changed here. Options:
  - Disallow the alt reading when the line's other numbers use dot-thousands.
  - Or reconcile quantity × unit_price against the grounded amount.
  - Or make the extract prompt name the `Rp`/IDR format explicitly.

## 6. Recommendation

**Variant C:** server flag on plus the two schema patterns, at the concurrency and fraction below.

1. **Server (decoding):** keep `--structured-outputs-config '{"backend":"xgrammar","disable_any_whitespace":true}'` (already the R19/Task 10 carry). Variant A shows it is needed on real documents too, because indented JSON overflows the line-count `max_tokens` on 60-item invoices.
2. **Schema:** add the two constraints to the schema the local provider sends to vLLM:
   - `NumField.raw_text` string branch `pattern: "^[^0-9]*[0-9].*$"`.
   - `evidence.items` `pattern: "^p[0-9]+l[0-9]+$"`.

   On real documents they never bound (C = B byte-for-byte at concurrency 1), so they cost nothing measurable. They are the part-1 guard against the `","` amount mode that the flag creates. If they go into `services/core/src/docintel/ai/schema.py` itself, R33 requires review and the Claude strict-schema test must pass; I did not run that test. Two alternatives:
   - Inject them only in `LocalProvider`, as `gate2.py schema_c()` does by overriding `model_json_schema`, which leaves the Claude schema untouched.
   - Or drop them and ship B: on this data B and C are equivalent, and C is insurance.
3. **Concurrency and fraction:**
   - LLM-only (reader server off): `--gpu-memory-utilization 0.85` and LLM_CONCURRENCY 4. This gave 19.2 docs/min, 2.6 GB free at peak, and no preemption.
   - With the reader server resident: keep 0.62 and the R19 default concurrency 2 (10.6 docs/min, 100 % valid).

**Bar** (≈ 97 % valid complete JSON on first attempt AND field accuracy not degraded vs the best variant): **met by C** (and B).
- First-attempt validity: C 280/280 = 100 % (c1–c4), B 140/140.
- Accuracy: C equals B exactly at concurrency 1. Against A, C is equal or better on synth and level on CORD within noise (mean .696 vs .701).
- Concurrency 3/4 means (.925–.934 synth, .696–.720 CORD) are within the batching-noise band of concurrency 1/2.

**Not met by A:** 92.9 % overall, 87.5 % on synth.

## 7. Concerns

- CORD accuracy is low in every variant: mean about 0.70, grounded rate about 0.67.
  - Dot-thousands misreads drive the header errors.
  - The `unit_price` grounding gap (§5) lets wrong cells through.
  - cord-0005 `8,00` is a reader error.
- Hallucinated, well-formed evidence IDs (synth-0023) waste a fully correct extraction: grounding rejects every field.
  - A per-document retry or re-ask when every cited ID is unknown would recover it.
  - A dynamic enum of the document's real line IDs would prevent it, at the cost of a per-request schema.
- Stacked-layout descriptions (`… Qty 3 × 15.00`) make 60-item synth documents flip between 60/60 and 0/60, depending on batch composition. This is a prompt issue.
- Credit-note items with negative quantities (synth-0092) are never extracted.

## 8. Disclosures and what I skipped

- **Temperature 0 is not reproducible under batching.** C-c1 vs C-c3: 42/70 identical first outputs. C-c1 vs C-c4: 46/70. B-c2 vs C-c2: 61/70.
- **30 CORD test images were used for the reader comparison** (Task 8b, R20). This gate used CORD VALIDATION 0–29 only.
- **All numbers are FP8 (online `--quantization fp8`).**
- **Skipped:**
  - Concurrency 3/4 at 0.62 and concurrency 2 at 0.85. The fraction and concurrency effects are not separated by a run; KV usage (21 % peak) is the argument.
  - A at concurrency 2 (A failed the bar at concurrency 1).
  - B at concurrency 3/4 (C = B at concurrency 1).
  - Any fraction other than 0.62 / 0.85.
  - The Claude strict-schema test for the `pattern` change.
- **Possible confound.** A `docintel-*` compose stack (another session) was up during all runs, with `docintel-ocr` restart-looping. None of it used the GPU (`nvidia-smi` compute apps showed only vLLM). CPU contention with it may add a little latency.
- **Cleanup.** All containers I started (`g2-llm-off`, `g2-llm-085`) and the inherited `g2-llm-on` are stopped and removed. The `gpumem` sampler loop and the stray `tail -f` are killed. The GPU is back to 115 MiB.
