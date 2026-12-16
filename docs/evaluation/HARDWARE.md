# Hardware and serving settings

Facts about the RTX 4090 machine were read on 2026-12-13 from `nvidia-smi`, `lscpu` and `free -h` on the evaluation machine, and from `compose.gpu.yaml` and `docs/stack-verification.md`. The run settings at the end come from the result files.

## Machine

| Item | Value |
|---|---|
| GPU | NVIDIA GeForce RTX 4090 |
| VRAM | 24,564 MiB |
| Driver | 595.99.02 |
| CPU | 13th Gen Intel Core i9-13900K, 1 socket |
| CPU threads | 32 (2 threads per core; `lscpu` printed 23 cores per socket) |
| RAM | 62 GiB total |
| Docker / Compose | 29.8.0 / v5.5.1 (stack-verification) |

The GPU is shared. Another user's process held about 2 GB of VRAM at times, and stack-verification measured the margin with it present. GPU memory held by other processes during the final 4090 runs was not recorded with `nvidia-smi`, so it is not known. The machine was not quiet for the whole window: from 12:10:19 to 12:42:24 UTC a second copy of the stack (parser, OCR and worker on this CPU, its LLM on DGX Spark (GB10)) ran a 60-document dev check. That overlaps the synth_scan test run and the concurrency-1 latency run (see METHOD.md section 6).

## Model serving (`compose.gpu.yaml`)

| Setting | Value |
|---|---|
| Image | `vllm/vllm-openai:v0.35.0` (digest pinned in the compose file) |
| Model | `Qwen/Qwen3.5-9B`, revision `c202236235762e1c871ad0ccb60c8ee5ba337b9a` |
| Quantisation | online FP8 of the BF16 weights (no official FP8 repo) |
| Context | `--max-model-len 32768` |
| Sequences | `--max-num-seqs 16` |
| GPU memory | `--gpu-memory-utilization 0.85` (0.62 with the vl-reader profile) |
| Reasoning | `--reasoning-parser qwen3` |
| Images per prompt | 4, no video |
| Structured output | xgrammar, whitespace disabled |
| Sampling | temperature 0 |
| Weights | read-only host cache, `HF_HUB_OFFLINE=1` |
| Container limits | `/tmp` tmpfs 4 GB with `exec` (Triton needs it), 28 GB memory cap, 2 GB shm |
| Worker LLM concurrency | `LLM_CONCURRENCY` 8 in the final runs (`/config` `llm_concurrency` 8 in every final result file); 2 with the vl-reader profile |

Measured with this configuration (stack-verification and spec section 4, before the final runs): about 19 documents per minute at concurrency 4, peak 21.95 GB of VRAM. These are probe measurements, not results of the evaluation.

## Readers and embeddings

| Item | Value |
|---|---|
| Default OCR engine | RapidOCR 3.10.1 on CPU (PP-OCRv6 detection and recognition models) |
| Optional reader | PaddleOCR-VL-1.8, revision `104b2c073daf3dd0fa96d2f1eca46c5002f0e6f5`, served by vLLM at 0.15 GPU share, profile `vl-reader`, ablation only |
| Embeddings | `Qwen/Qwen3-Embedding-0.6B`, revision `97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3`, on CPU in every mode |
| Reader used in the final runs | RapidOCR in every final run (`/config` `ocr_engine` rapidocr). Verified from page engines where pages were OCR'd: 131 pages in each synth_scan run, 99 in CORD, 346 in SROIE. The text-layer runs (synth, streams, register, scale) send no page to OCR. |

## Second host: RTX PRO 6000 (scale run and SROIE)

Source: [`hosts/pro6000-report.md`](hosts/pro6000-report.md) and `eval/results/logs/`.

| Item | Value |
|---|---|
| GPU | NVIDIA RTX PRO 6000 Blackwell, 96 GB (x86_64 host on the LAN) |
| Images and build | the same 9 image IDs as the 4090 stack (`docker save` and `load`, no rebuild); `/config` `build_id` 409b088033dc, as on the 4090 |
| Model | the same Qwen3.5-9B snapshot (sha256 of all 16 files checked), FP8, vLLM 0.35.0, `--max-model-len 32768`, `--max-num-seqs 16` |
| Difference | `--gpu-memory-utilization 0.22` (20.9 GiB of 94.96), to keep the same memory budget as the 4090; KV cache 229,376 tokens |
| Worker | `LLM_CONCURRENCY` 8, harness concurrency 12, as on the 4090 |
| GPU at the start of its queue (18:31:23 local, 12:31:23 UTC) | only our vLLM process, 21,504 MiB; 21,635 of 97,887 MiB used, 0 % utilisation (`eval/results/logs/pro6000-gpu-at-start.txt`). Other users' jobs had been stopped by the owner; the GPU was not checked again during the runs |
| Parity gate (60 dev documents, before any held-out run) | inside the 4090's three-run range plus or minus 0.02 on every gated metric; 11.50 documents per minute |
| Runs | scale (1000 pages, 12:31:28 to 13:44:19 UTC), then SROIE test (13:44:28 to 14:10:10 UTC) |

Peak container memory for the scale run was not measured on this host: the sampler can only read the docker of the machine running the harness.

## DGX Spark (GB10) runs (the two DGX columns, 2026-12-13 to 2026-12-15)

Source: the run settings recorded in the DGX result files (`run_info` and `/config`).

| Item | Value |
|---|---|
| Hardware | NVIDIA DGX Spark (GB10, aarch64, 121.6 GiB of unified memory shared by CPU and GPU) |
| What ran there | the LLM only. The document pipeline (parser, OCR, embeddings, worker, database, object store) ran in Docker on the x86 machine described above, on its CPU; its RTX 4090 ran no model in these runs |
| Qwen3.5-9B | the same snapshot as on the 4090 (`c202236235762e1c871ad0ccb60c8ee5ba337b9a`, sha256 of all 16 files checked), online FP8, `--max-model-len 32768`, `--reasoning-parser qwen3`, 4 images and no video per prompt, xgrammar with whitespace disabled; vLLM 0.34.0 or 0.35.0, whose attention kernels differ by build |
| Qwen4-35B-A3B | weights `local-inference-lab/Qwen4-35B-A3B-NVFP4` (snapshot `2dcbb0b`, every file checked against its hash), served as `qwen4-35b-a3b`, mixed NVFP4 quantisation, FP8 KV cache, speculative decoding with 3 draft tokens; the pipeline caps context at 32,768 tokens |

The DGX Spark runs used identical DGX Spark (GB10) hardware serving the same model files behind a load balancer or a hosted endpoint, and each server was checked against a reference on a 60-document development subset before use. Some datasets were re-run after infrastructure interruptions; only complete runs are scored (the broken attempts are kept in `eval/results/superseded/`). Throughput on DGX Spark is not comparable with the single-GPU numbers.

### Run settings of the DGX runs

From the result files; times are UTC. Concurrency is the harness's documents in flight, then the worker's `LLM_CONCURRENCY`. `LLM_RPM` was raised as a throttle only.

| Run id | Model | Hardware | Dataset and split | Arm | Concurrency | LLM_RPM | build_id | Started | Finished |
|---|---|---|---|---|---|---|---|---|---|
| synth-test-local-baseline-dgx-q4-20261213T225639 | qwen4-35b-a3b | DGX Spark (GB10) | synth test | baseline | 8 (LLM 4) | 120 | 9cfda60336d9 | 2026-12-13 22:56:39 | 2026-12-13 23:26:55 |
| synth-test-local-baseline-dgx-9b-20261213T231249 | Qwen/Qwen3.5-9B | DGX Spark (GB10) | synth test | baseline | 16 (LLM 16) | 120 | 9cfda60336d9 | 2026-12-13 23:12:49 | 2026-12-13 23:29:54 |
| synth_scan-test-local-baseline-dgx-q4-rerun-20261214T060356 | qwen4-35b-a3b | DGX Spark (GB10) | synth_scan test | baseline | 8 (LLM 4) | 120 | 9cfda60336d9 | 2026-12-14 06:03:56 | 2026-12-14 07:35:38 |
| synth-test-local-baseline-dgx-q4-latency-20261214T073547 | qwen4-35b-a3b | DGX Spark (GB10) | synth test | baseline | 1 (LLM 4) | 120 | 9cfda60336d9 | 2026-12-14 07:35:47 | 2026-12-14 07:53:56 |
| streams-test-local-baseline-dgx-q4-20261214T075359 | qwen4-35b-a3b | DGX Spark (GB10) | streams test | baseline | 8 (LLM 4) | 120 | 9cfda60336d9 | 2026-12-14 07:53:59 | 2026-12-14 08:45:55 |
| register-test-local-baseline-dgx-q4-20261214T084558 | qwen4-35b-a3b | DGX Spark (GB10) | register test | baseline | 8 (LLM 4) | 120 | 9cfda60336d9 | 2026-12-14 08:45:58 | 2026-12-14 09:20:10 |
| synth-test-local-grounding_mode-off-dgx-q4-no_grounding-20261214T092018 | qwen4-35b-a3b | DGX Spark (GB10) | synth test | grounding_mode=off | 8 (LLM 4) | 120 | 9cfda60336d9 | 2026-12-14 09:20:18 | 2026-12-14 09:49:48 |
| synth-test-local-second_reader-off-dgx-q4-no_second_reader-20261214T095004 | qwen4-35b-a3b | DGX Spark (GB10) | synth test | second_reader=off | 8 (LLM 4) | 120 | 9cfda60336d9 | 2026-12-14 09:50:04 | 2026-12-14 10:16:08 |
| synth_scan-test-local-extract_send_images-never-dgx-q4-text_only-20261214T104214 | qwen4-35b-a3b | DGX Spark (GB10) | synth_scan test | extract_send_images=never | 16 (LLM 12) | 240 | 9cfda60336d9 | 2026-12-14 10:42:14 | 2026-12-14 10:53:50 |
| cord-test-local-baseline-dgx-q4-20261214T105407 | qwen4-35b-a3b | DGX Spark (GB10) | cord test | baseline | 16 (LLM 12) | 240 | 9cfda60336d9 | 2026-12-14 10:54:07 | 2026-12-14 10:57:58 |
| sroie-test-local-baseline-dgx-q4-20261214T105814 | qwen4-35b-a3b | DGX Spark (GB10) | sroie test | baseline | 16 (LLM 12) | 240 | 9cfda60336d9 | 2026-12-14 10:58:14 | 2026-12-14 11:16:31 |
| scale-scale-local-baseline-dgx-q4-rerun-20261214T133242 | qwen4-35b-a3b | DGX Spark (GB10) | scale scale | baseline | 16 (LLM 4) | 240 | 9cfda60336d9 | 2026-12-14 13:32:42 | 2026-12-14 17:30:25 |
| synth_scan-test-local-baseline-dgx-q4-retry-20261214T173028 | qwen4-35b-a3b | DGX Spark (GB10) | synth_scan test | baseline | 8 (LLM 4) | 240 | 9cfda60336d9 | 2026-12-14 17:30:28 | 2026-12-14 17:42:09 |
| synth_scan-test-local-baseline-dgx-9b-pool2-20261214T201345 | Qwen/Qwen3.5-9B | DGX Spark (GB10) | synth_scan test | baseline | 16 (LLM 16) | 120 | 9cfda60336d9 | 2026-12-14 20:13:45 | 2026-12-14 20:44:30 |
| cord-test-local-baseline-dgx-9b-pool2-20261214T204704 | Qwen/Qwen3.5-9B | DGX Spark (GB10) | cord test | baseline | 16 (LLM 16) | 120 | 9cfda60336d9 | 2026-12-14 20:47:04 | 2026-12-14 20:51:11 |
| sroie-test-local-baseline-dgx-9b-pool2-20261214T205125 | Qwen/Qwen3.5-9B | DGX Spark (GB10) | sroie test | baseline | 16 (LLM 16) | 120 | 9cfda60336d9 | 2026-12-14 20:51:25 | 2026-12-14 21:09:38 |
| streams-test-local-baseline-dgx-9b-pool2-20261214T211032 | Qwen/Qwen3.5-9B | DGX Spark (GB10) | streams test | baseline | 24 (LLM 24) | 120 | 9cfda60336d9 | 2026-12-14 21:10:32 | 2026-12-14 22:25:22 |
| register-test-local-baseline-dgx-9b-pool2-20261214T222525 | Qwen/Qwen3.5-9B | DGX Spark (GB10) | register test | baseline | 24 (LLM 24) | 120 | 9cfda60336d9 | 2026-12-14 22:25:25 | 2026-12-14 22:39:39 |
| synth-test-local-grounding_mode-off-dgx-9b-pool2-20261214T223946 | Qwen/Qwen3.5-9B | DGX Spark (GB10) | synth test | grounding_mode=off | 24 (LLM 24) | 120 | 9cfda60336d9 | 2026-12-14 22:39:46 | 2026-12-14 22:51:46 |
| synth-test-local-second_reader-off-dgx-9b-pool2-20261214T225159 | Qwen/Qwen3.5-9B | DGX Spark (GB10) | synth test | second_reader=off | 24 (LLM 24) | 120 | 9cfda60336d9 | 2026-12-14 22:51:59 | 2026-12-14 23:02:32 |
| synth_scan-test-local-extract_send_images-never-dgx-9b-pool2-20261214T230245 | Qwen/Qwen3.5-9B | DGX Spark (GB10) | synth_scan test | extract_send_images=never | 24 (LLM 24) | 120 | 9cfda60336d9 | 2026-12-14 23:02:45 | 2026-12-14 23:15:48 |
| synth-test-local-baseline-dgx-9b-pool2-latency-20261214T231601 | Qwen/Qwen3.5-9B | DGX Spark (GB10) | synth test | baseline | 1 (LLM 24) | 120 | 9cfda60336d9 | 2026-12-14 23:16:01 | 2026-12-14 23:47:59 |
| scale-scale-local-baseline-dgx-9b-pool2-20261214T234802 | Qwen/Qwen3.5-9B | DGX Spark (GB10) | scale scale | baseline | 24 (LLM 24) | 120 | 9cfda60336d9 | 2026-12-14 23:48:02 | 2026-12-15 01:18:44 |

## Run settings from the result files (published runs)

Times are UTC. Concurrency is the harness's documents in flight, then the worker's `LLM_CONCURRENCY` from `/config`. The host comes from the run label and the queue log (`eval/results/logs/runner-pro6000.txt`, `eval/results/logs-final-4090.txt`); the result files do not record it.

| Run id | Host | Dataset and split | Arm | Concurrency | Provider and model | build_id | Started | Finished |
|---|---|---|---|---|---|---|---|---|
| cord-test-local-baseline-final-4090-20261213T135538 | RTX 4090 | cord test | baseline | 12 (LLM 8) | local, Qwen/Qwen3.5-9B | 409b088033dc | 2026-12-13 13:55:38 | 2026-12-13 14:02:02 |
| register-test-local-baseline-final-4090-harnessfix-20261213T142524 | RTX 4090 | register test | baseline | 12 (LLM 8) | local, Qwen/Qwen3.5-9B | 2532a9a7c993 | 2026-12-13 14:25:24 | 2026-12-13 14:38:35 |
| scale-scale-local-baseline-final-pro6000-20261213T123128 | RTX PRO 6000 | scale scale | baseline | 12 (LLM 8) | local, Qwen/Qwen3.5-9B | 409b088033dc | 2026-12-13 12:31:28 | 2026-12-13 13:44:19 |
| sroie-test-local-baseline-final-pro6000-20261213T134428 | RTX PRO 6000 | sroie test | baseline | 12 (LLM 8) | local, Qwen/Qwen3.5-9B | 409b088033dc | 2026-12-13 13:44:28 | 2026-12-13 14:10:10 |
| streams-test-local-baseline-final-4090-20261213T131221 | RTX 4090 | streams test | baseline | 12 (LLM 8) | local, Qwen/Qwen3.5-9B | 409b088033dc | 2026-12-13 13:12:21 | 2026-12-13 13:42:28 |
| synth-dev-local-none-dev-calib-20261213T080435 | RTX 4090 | synth dev (calibration run before the freeze, not a final run) | baseline (not recorded) | 6 (LLM 4) | local, Qwen/Qwen3.5-9B | not recorded | 2026-12-13 08:04:35 | 2026-12-13 08:32:08 |
| synth-test-local-baseline-final-20261213T120107 | RTX 4090 | synth test | baseline | 12 (LLM 8) | local, Qwen/Qwen3.5-9B | 409b088033dc | 2026-12-13 12:01:07 | 2026-12-13 12:11:08 |
| synth-test-local-baseline-final-latency-20261213T122943 | RTX 4090 | synth test | baseline | 1 (LLM 8) | local, Qwen/Qwen3.5-9B | 409b088033dc | 2026-12-13 12:29:43 | 2026-12-13 12:42:09 |
| synth-test-local-grounding_mode-off-no_grounding-20261213T125325 | RTX 4090 | synth test | grounding_mode=off | 12 (LLM 8) | local, Qwen/Qwen3.5-9B | 409b088033dc | 2026-12-13 12:53:25 | 2026-12-13 13:02:53 |
| synth-test-local-second_reader-off-no_second_reader-20261213T130306 | RTX 4090 | synth test | second_reader=off | 12 (LLM 8) | local, Qwen/Qwen3.5-9B | 409b088033dc | 2026-12-13 13:03:06 | 2026-12-13 13:11:51 |
| synth_scan-test-local-baseline-final-20261213T121116 | RTX 4090 | synth_scan test | baseline | 12 (LLM 8) | local, Qwen/Qwen3.5-9B | 409b088033dc | 2026-12-13 12:11:16 | 2026-12-13 12:28:51 |
| synth_scan-test-local-extract_send_images-never-text_only-20261213T124215 | RTX 4090 | synth_scan test | extract_send_images=never | 12 (LLM 8) | local, Qwen/Qwen3.5-9B | 409b088033dc | 2026-12-13 12:42:15 | 2026-12-13 12:53:11 |

The register run is a re-run after a harness fix (see REPORT.md). It ran on the 4090 dev stack after that stack had been rebuilt with a post-freeze fix, so its build_id differs. That fix makes three LLM error classes picklable and corrects a docstring in `pipeline/ground.py` ([`hosts/postfreeze-report.md`](hosts/postfreeze-report.md)); no other file of the core package changed after the final runs started (only `ai/provider.py` and `pipeline/ground.py` are newer than the first final result file), so the reconciliation code (`reconcile/match.py`, `api/reconcile.py`) is the frozen code. The superseded first register run (build 409b088033dc) is in `eval/results/superseded/`.

Build id and prompt versions are in the Provenance table of REPORT.md.
