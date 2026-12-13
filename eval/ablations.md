# Ablation plan (contracts §5)

There is no per-request header. Each ablation is a worker restart with an env override. `make eval-ablate ABL=<name>` (eval/ablate.sh) restarts the worker with the compose files the running stack uses (read from the worker container's labels; `GPU=1` is only the fallback when none runs), checks the setting, runs the evaluation and restores the worker. After the restore it checks that `/config` shows the same provider as before and fails loudly otherwise.

| ABL | Worker env | /config keys checked | run.py flag | Arm recorded | Notes |
|---|---|---|---|---|---|
| none | (none) | `extract_send_images=ocr_pages second_reader=always grounding_mode=on` | `--ablation none` | `baseline` | the local defaults: images only for OCR pages |
| no_grounding | `GROUNDING_MODE=off EVAL_MODE=true` | `grounding_mode=off` | `--ablation no_grounding` | `grounding_mode=off` | the API refuses `GROUNDING_MODE=off` without `EVAL_MODE=true` |
| no_second_reader | `SECOND_READER=off` | `second_reader=off` | `--ablation no_second_reader` | `second_reader=off` | |
| text_only | `EXTRACT_SEND_IMAGES=never` | `extract_send_images=never` | `--ablation text_only` | `extract_send_images=never` | refused on synth, streams and register (see below); use `DATASET=synth_scan` (or cord, sroie) |
| text_image | `EXTRACT_SEND_IMAGES=always` | `extract_send_images=always` | `--ablation text_image` | `extract_send_images=always` | the text+image arm; on text-layer datasets this, not text_only, is the comparison with the baseline |
| rapidocr | `OCR_ENGINE=rapidocr` | `ocr_engine=rapidocr` | `--ocr rapidocr` | `baseline` | default reader |
| paddleocr_vl | `OCR_ENGINE=paddleocr_vl LLM_GPU_UTIL=0.62 LLM_CONCURRENCY=2` | `ocr_engine=paddleocr_vl` | `--ocr paddleocr_vl` | `ocr_engine=paddleocr_vl` | needs `GPU=1` and `--profile vl-reader` up first (compose.gpu.yaml header); vllm-llm must be recreated at 0.62. Do not publish until the reader caveat below is resolved |
| local | `LLM_PROVIDER=local` | `provider=local` | `--provider local` | `baseline` | every run is local (R7) |

Variables for the script: `GPU=1` adds compose.gpu.yaml; `DATASET`, `SPLIT` and `LIMIT` are passed through. Extra arguments after the ablation name go to `eval.run`. `--switch-only` proves the switch and restores without running.

Manual form: `EVAL_ABL_ENV=/tmp/abl.env docker compose -f compose.yaml -f eval/compose.ablation.yaml up -d --no-deps --force-recreate worker`. Restore with `docker compose up -d --no-deps --force-recreate worker`.

## What the script and the harness guarantee

- **The switch is checked, and a failed check stops the run.** `ablate.sh` polls `/config` for about a minute until it shows every expected key. Otherwise it exits non-zero, runs nothing and restores the worker.
- **The settings row must be fresh.** `/config` serves the row the worker publishes at startup. `ablate.sh` compares `/config`'s `worker_settings_updated_at` (added by core round CE1) with the worker container's start time (`docker inspect`), and requires the row to be newer. If `/config` has no `worker_settings_updated_at`, the check refuses with an error naming CE1. If docker cannot report the start time, it says "freshness NOT checked" and relies on the value check alone.
- **`eval.run` checks again.** It refuses a run whose `/config` contradicts `--ablation`, `--provider` or `--ocr`. It also refuses one whose `calibration_fitted` differs from the checkout's calibration.json.
- **Runs are named by what the live config changes** from the local baseline (`arm`), not by the flags used to start them. The report labels each run with its arm and its live `extract_send_images`, `second_reader` and `grounding_mode`. The image default depends on the provider: `ocr_pages` for local, `always` for claude. A claude baseline is therefore `--ablation none` with `always`, and `text_image` is refused there as a no-op.

## Caveats

- **text_only on text-layer datasets is a no-op (I9).** The synthetic PDFs are born-digital; 187 of 188 dev-snapshot pages were read from the text layer. The local baseline `EXTRACT_SEND_IMAGES=ocr_pages` already sends no image for a text-layer page. On synth, streams and register, `eval.run` refuses `--ablation text_only`, and the report notes that the baseline is text only there. The baseline must never be described as "text plus image".
- **The reader is not verified per page (C2).** `OCR_ENGINE` on the worker is only echoed into `/config`. The OCR service picks its engine from its own environment and falls back to RapidOCR per page. `eval.run` records the engine of every page the API reports (`page_engines`), and with an explicit `--ocr` it stops as soon as a page shows another engine. The report names the reader only when the pages confirm it, and shows "READER MISMATCH" otherwise. Today's API returns no page engine (`PageRef` has `page_no`, `width` and `height` only), so every reader label reads "per /config, not verified per page". A paddleocr_vl comparison must not be published until the core exposes `pages[].engine`.
- **The worker has no HTTP endpoint.** The script waits on the api's `/healthz`, then on `printenv` inside the worker and on `/config`.
