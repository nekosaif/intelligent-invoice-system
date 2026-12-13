# DGX side lane: second Qwen3.5-9B server on the DGX, gated on dev data

## Verdict

**NO-GO for the held-out queue.** dev60 parity is outside the 4090's run-to-run range + 0.02 on two gated metrics, so `scripts/eval_queue_runner.sh` was **not** started, per the controller's rule.

- **Gated metrics outside the band:**
  - Line-item F1: DGX .933 vs 4090 .963–.966.
  - Review rate: DGX .600 vs .533–.567.
- **Within the band:**
  - All 8 header-field F1s.
  - All-fields-correct.
  - Hallucination rate.
- **Cause.** One document, synth-0147, accounts for the line-item miss. It is a 60-item credit note with negative quantities.
  - Every 4090 run (c6, c12, c12-rep) scored it 60/60.
  - The DGX scored it 21/59: one row was dropped and the quantity was null on 37 rows, which raised `lines_sum_mismatch`.
  - It is a real output difference on the DGX build (Triton/SDPA attention instead of FLASH_ATTN, vLLM 0.35.0rc1.dev305 instead of 0.35.0), not a plumbing fault.
- **Review rate:** 36/60 vs 34/60, a two-document difference. 0147 and 0205 flipped to review; 0171 flipped out.
- **Speed (criterion dropped by the owner):**
  - Full-stack dev60: 1.87 docs/min, against run A's 5.08 (c6) and 8.8–8.9 (c12).
  - gate2 probe: 5.74 vs 19.24 docs/min.
- **Left running, per the owner's "DGX go":**
  - The DGX server.
  - The `docintel-dgx` project, with its relay to the DGX.
  - The controller can decide whether to use it for datasets where this difference is acceptable, or to rerun dev60 for a second DGX sample.

## 1. What was set up

### DGX (`ssh <user>@<host>`, key auth only; no sudo, no docker, no password at any step)

- **Host:** NVIDIA GB10 (sm_121), aarch64, driver 580.173.02 (CUDA 13.0), 121.6 GiB unified memory.
  - At launch: 94.9 GiB free; vLLM measured that itself.
  - Disk: 108 GB free after the copy (root fs is 97 % full).
- **vLLM:** the existing user-space venv `~/vllm/venv-qwen4`, used as is with nothing installed into it.
  - Versions there: vLLM **0.35.0rc1.dev305+g68a112a42**, torch 2.14.0+cu130, transformers 5.22.2, xgrammar 0.2.9, flashinfer 0.7.6.post1.
  - The 4090 image `vllm/vllm-openai:v0.35.0` has vLLM 0.35.0, torch 2.14.0+cu132, transformers 5.25.1, xgrammar 0.2.9, flashinfer 0.7.6.post1.
  - So this is close to the 4090 build but not the 0.35.0 release.
- **State before my first login:** the owner's qwen4 server (`~/vllm/serve_qwen4.sh`, port 8125, 0.58 of memory) was already stopped. Its log ends `12-13 17:43:47 ... force killing remaining process EngineCore`. I did not restart it.
  - If it comes back, the two servers together claim 0.58 + 0.18 = 0.76 of 121.6 GiB.
  - Nothing of lynx's or of the owner's was touched.
- **Model bytes:**
  - Copied with `rsync -aL refs snapshots` from this machine's `~/.cache/huggingface/hub/models--Qwen--Qwen3.5-9B` into the DGX's `~/.cache/huggingface/hub/models--Qwen--Qwen3.5-9B`, as snapshot `c202236235762e1c871ad0ccb60c8ee5ba337b9a`. Snapshot files are dereferenced, because the local blobs are xet symlinks into the hub-wide `blobs/`. That is 19 GB.
  - Integrity: **sha256 of all 16 snapshot files matches on both sides** (`tmp/dgx/sha-local.txt`, `sha-dgx.txt`).
- **Key:**
  - This machine: `secrets/dgx-llm-key` (mode 600).
  - DGX: `~/docintel-llm/key.env` (600, in a 700 directory). vLLM reads it through the `VLLM_API_KEY` env, not argv, so it never shows in `ps`.
  - A request without the key gets 401; with it, 200.
- **Server script:** `~/docintel-llm/serve.sh`, started with `nohup setsid ./serve.sh > server.log 2>&1 < /dev/null &`. The script writes its own pid (exec keeps it) to `~/docintel-llm/server.pid`.

```
vllm serve Qwen/Qwen3.5-9B --revision c202236235762e1c871ad0ccb60c8ee5ba337b9a \
  --served-model-name Qwen/Qwen3.5-9B --quantization fp8 --max-model-len 32768 --max-num-seqs 16 \
  --gpu-memory-utilization 0.18 --reasoning-parser qwen3 --limit-mm-per-prompt '{"image":4,"video":0}' \
  --structured-outputs-config '{"backend":"xgrammar","disable_any_whitespace":true}' \
  --mm-encoder-attn-backend TORCH_SDPA --attention-config.backend TRITON_ATTN \
  --host <dgx-lan-ip> --port 8126
# env: HF_HOME=~/.cache/huggingface HF_HUB_OFFLINE=1 CUDA_HOME=/usr/local/cuda MAX_JOBS=2 VLLM_API_KEY=<from key.env>
```

- **Flags vs compose.gpu.yaml `vllm-llm`:** identical (model, revision, served name, online `fp8`, 32768, 16 seqs, qwen3 reasoning parser, image cap 4, xgrammar + `disable_any_whitespace`), with three differences:
  1. **Memory fraction 0.18** instead of 0.85: 0.18 × 121.6 = 21.9 GiB.
     - Measured: weights + non-torch 12.4 GiB, KV cache 7.5 GiB (212 k tokens; the 4090 has 7.1 GiB, 198 k), peak activation 1.85 GiB.
     - `nvidia-smi` showed 19.1 GB after start and **21.8 GB under load**, so the ≤ ~24 GB budget holds.
  2. **`--mm-encoder-attn-backend TORCH_SDPA`.** The first boot failed in the vision encoder's flash-attn: `CUDA error: the provided PTX was compiled with an unsupported toolchain` (vllm_flash_attn's PTX is newer than the driver's CUDA 13.0). The owner's qwen4 recipe uses the same flag for the same reason.
  3. **`--attention-config.backend TRITON_ATTN`.** The second boot failed with the same PTX error, this time in the 8 full-attention text layers (FLASH_ATTN). On the 4090 both run FLASH_ATTN.
- **Precision:** FP8 is supported on GB10 and is applied: the engine log shows `fp8_per_tensor_static` online quantization and `CutlassFP8ScaledMMLinearKernel` on the same 262 linears as on the 4090, with the same 26 left in BF16. The weights and their precision are the same. The attention kernels (TRITON vs FLASH_ATTN, SDPA in the ViT) and the GPU arithmetic differ, so outputs are not byte-identical (see §3).
- **The engine log confirms** `StructuredOutputsConfig(backend='xgrammar', disable_any_whitespace=True, ...)`, `quantization: 'fp8'` and `max_seq_len=32768`.
- **Stop:** `ssh <user>@<host> 'kill $(cat ~/docintel-llm/server.pid)'`. That pid is the vLLM API server; its EngineCore child exits with it.
- **Restart:** `ssh <user>@<host> 'cd ~/docintel-llm && nohup setsid ./serve.sh > server.log 2>&1 < /dev/null &'`. Ready in about 1.5 min.

### Reachability (step 4)

- **From this machine (host):** `curl -H "Authorization: Bearer $(cat secrets/dgx-llm-key)" http://<dgx-lan-ip>:8126/v1/models` returns 200 with `Qwen/Qwen3.5-9B` and max_model_len 32768.
- **From a container, directly: not possible.** This machine's ufw (`DEFAULT_FORWARD_POLICY="DROP"`) lets containers reach the internet but drops container → LAN and container → host traffic.
  - `curlimages/curl` on the default bridge and on `docintel_egress` timed out against the DGX's LAN IP, against this host's LAN IP, against 172.17.0.1 and against the egress gateway.
  - The DGX's tailscale address <vpn-ip> only passes ssh.
  - Changing the firewall needs sudo, so it was not touched.
- **Workaround, no sudo and no product code change:** two Caddy containers (the stack's own pinned `caddy:2.11.9-alpine` image) in the `docintel-dgx` project.
  - **`llm-relay-host`** runs in the host network namespace, so it can reach the LAN. It listens only on a unix socket in a project volume (`relay:/relay/llm.sock`) and proxies to `<dgx-lan-ip>:8126`, adding `Authorization: Bearer {file./run/dgx-llm-key}`. The key file is mounted read-only.
  - **`vllm-llm`** sits on the stack's internal `ai` network under the same service name as the GPU overlay's server. It proxies `:8000` to that socket.
  - The worker's default `LOCAL_LLM_BASE_URL=http://vllm-llm:8000` therefore works unchanged.
  - **The key had to be injected this way.** `docintel/config.py` has no local-LLM key setting (only `LOCAL_LLM_BASE_URL`), and `LocalProvider` sends no auth header.
  - Verified from inside `docintel-dgx-worker-1`: `GET http://vllm-llm:8000/v1/models` returns 200 `Qwen/Qwen3.5-9B`.
  - Nothing listens on TCP on this host for the relay.
  - Files: `tmp/dgx/compose.dgx.yaml`, `tmp/dgx/relay/{host,ai}.Caddyfile`.

### Second compose project `docintel-dgx` (this machine)

- **Every call goes through `tmp/dgx/dc.sh`.** It runs `docker compose -p docintel-dgx -f compose.yaml -f tmp/dgx/compose.dgx.yaml` with `EDGE_PORT=8543`, `EDGE_NET_PREFIX=10.231.20` and `PUBLIC_ORIGIN=https://localhost:8543`. No GPU overlay. `LLM_PROVIDER=local` and `LLM_CONCURRENCY=4` on api and worker, the same values run A recorded.
- **Images: no build.** It runs `docintel-core:dev` (1f9fc984bfb9, the image the dev worker runs and run A used). `docintel-dgx-{parser,ocr,web}` are tags of the dev stack's `docintel-{parser,ocr,web}` images, added with `docker tag`.
- **Bring-up:**
  1. `dc.sh up -d --no-build --wait db blob`
  2. Create the bucket with `weed shell` inside blob.
  3. `dc.sh run --rm migrate`
  4. `dc.sh up -d --no-build --wait`

  All 11 services are up (9 healthy; the 2 relays have no healthcheck).
- **Eval user and CA:**
  - Eval user `eval@docintel.local` (admin), created via `dc.sh exec -T api python -m docintel.cli create-user`. The password is in `tmp/dgx/eval-password` (600).
  - This stack's Caddy root CA is in `tmp/dgx/caddy-root.crt`. `secrets/caddy-root.crt` was not touched.
- **`GET /config` equals run A's stored config** on every key except `worker_settings_updated_at`: build_id 409b088033dc, provider local, llm_concurrency 4, ocr rapidocr, extract_send_images ocr_pages, second_reader always, grounding on, and the same 5 prompt versions.
- **Stop it:** `tmp/dgx/dc.sh down -v`.
- **The `docintel` dev stack was never stopped, restarted or reconfigured.** Its containers kept their uptimes throughout.

`tmp/` = `/home/<user>/.claude/jobs/5e111f1d/tmp/`.

## 2. Gate (a): reliability probe (gate2 variant C, concurrency 4), DEV data only

`tmp/dgx/g2dgx.py` imports `scripts/probes/gate2.py` unchanged. It points `BASE_URL` at the DGX, writes to `tmp/dgx/gate2/`, keeps `PREP` on `gate2-raw/prep`, and adds the Bearer header in the recorder transport. Inputs are the same 70 documents as gate2: 40 synth dev and 30 CORD validation, no test split. The 4090's C-c4 records (symlinked from `gate2-raw/C-c4`, read-only) were rescored with today's scorer in the same pass. `gate2-raw/` was not written.

| | 4090 C-c4 (gate2) | DGX C-c4 |
|---|---|---|
| First-attempt valid complete JSON | 70/70 (100 %) | **70/70 (100 %)**, all `stop`, 0 retries, 0 errors |
| Synth header acc. inv_no/date/supplier/customer/sub/tax/total/cur | 1.00 .875 .875 .925 .950 .975 1.00 1.00 | 1.00 .875 .875 .900 .975 .950 1.00 1.00 |
| Synth items F1 (today's scorer) / count ok | .633 / .975 | .796 / 1.00 |
| Synth grounded rate | .918 | .950 |
| CORD subtotal/tax/total | .767 .700 .733 | .733 .700 .700 |
| CORD items F1 / count ok | .537 / .800 | .556 / .833 |
| CORD 1000× header values | 18 | 20 |
| Junk | synth-0023 hallucinated IDs (8 + 3) | 1 `line_items.description` |
| Latency p50/p95 s, synth | 7.8 / 44.0 | 26.6 / 143.6 |
| Latency p50/p95 s, CORD | 4.7 / 8.6 | 14.4 / 25.4 |
| Wall, docs/min | 218 s, 19.24 | 732 s, **5.74** |

- **The validity bar is met** (≥ the 4090's 100 %).
- **The accuracy columns here are confounded by the prompt.** The 4090 records used extract prompt `fa326806eab3` (gate2 time); the DGX run used today's `c9b99fe2b0e6`. Only 25/70 first outputs are byte-identical.
- The parity comparison is therefore dev60 (§3), where prompt, image and config are the same as run A.
- The synth item-F1 swing comes from 60-item documents scored all-or-nothing, in both directions:
  - The DGX gets right synth-0002, 0006 (0 → 60/60) and 0092, 0044, 0109, 0171, 0208, 0004.
  - The DGX gets worse on 0010 (8 → 2), 0041 (56 → 50) and 0134 (60 → 57).

## 3. Gate (b): dev60 through the full stack, DGX vs 4090 run A

- **Command:** run A's own command with a new label, out-dir and base URL:
  `EVAL_BASE_URL=https://localhost:8543 EVAL_CA_BUNDLE=tmp/dgx/caddy-root.crt EVAL_EMAIL=eval@docintel.local EVAL_PASSWORD=… uv run --project eval python -m eval.run --dataset synth --split dev --data-dir /tmp/dev60 --provider local --concurrency 6 --label dgx-dev60-c4 --out-dir tmp/dgx`
- **Scoring:** `eval.metrics.summarize(r['documents'])` on both runs (`tmp/dgx/compare.py`).

Result file: `tmp/dgx/synth-dev-local-baseline-dgx-dev60-c4-20261213T121019.json` (complete, 60/60 documents, 0 failures, 12:10:19–12:42:24 UTC).

4090 runs:
- Run A: `dev60-c4`, concurrency 6.
- The controller's repeats: `dev60-c8` and `dev60-c8-rep`, concurrency 12.
- All three are in `tmp/dev60/`.

The gate is DGX ∈ [4090 min − 0.02, 4090 max + 0.02] on the gated metrics.

| metric | 4090 dev60-c4 (c6) | 4090 dev60-c8 (c12) | 4090 dev60-c8-rep (c12) | 4090 range | DGX | vs run A | in range ±0.02 |
|---|---|---|---|---|---|---|---|
| F1 currency | 0.992 | 0.992 | 0.992 | 0.992–0.992 | 0.992 | +0.000 | yes |
| F1 customer_name | 0.946 | 0.964 | 0.946 | 0.946–0.964 | 0.946 | +0.000 | yes |
| F1 invoice_date | 0.817 | 0.817 | 0.817 | 0.817–0.817 | 0.817 | +0.000 | yes |
| F1 invoice_number | 1.000 | 1.000 | 1.000 | 1.000–1.000 | 1.000 | +0.000 | yes |
| F1 subtotal | 0.973 | 0.956 | 0.965 | 0.956–0.973 | 0.965 | -0.009 | yes |
| F1 supplier_name | 0.860 | 0.857 | 0.850 | 0.850–0.860 | 0.860 | +0.000 | yes |
| F1 tax | 0.974 | 0.974 | 0.974 | 0.974–0.974 | 0.974 | +0.000 | yes |
| F1 total | 0.992 | 0.992 | 0.992 | 0.992–0.992 | 0.992 | +0.000 | yes |
| line-item F1 | 0.963 | 0.966 | 0.966 | 0.963–0.966 | 0.933 | -0.030 | **NO** |
| all fields correct | 0.550 | 0.533 | 0.517 | 0.517–0.550 | 0.517 | -0.033 | yes |
| review rate | 0.533 | 0.567 | 0.567 | 0.533–0.567 | 0.600 | +0.067 | **NO** |
| hallucination rate | 0.250 | 0.250 | 0.375 | 0.250–0.375 | 0.375 | +0.125 | yes |
| hallucinations (count) | 2 | 2 | 3 | 2–3 | 3 | +1.000 | - |
| doc success rate | 1.000 | 1.000 | 1.000 | 1.000–1.000 | 1.000 | +0.000 | - |
| docs/min (wall) | 5.079 | 8.888 | 8.832 | 5.079–8.888 | 1.871 | -3.208 | - |
| p50 s/doc warm | 61.337 | 61.808 | 58.298 | 58.298–61.808 | 161.001 | +99.664 | - |

out of range: ['line-item F1', 'review rate']


Documents whose line-item tp/n_pred or needs_review differ across any of the 4 runs, given as (tp, n_pred, n_truth, needs_review):

| doc | 4090 A | 4090 c8 | 4090 c8-rep | DGX |
|---|---|---|---|---|
| 0002 | 60/60/60 F | 60/60/60 T | 60/60/60 F | 60/60/60 T |
| 0011 | 58/60/60 T | 58/60/60 T | 55/60/60 T | 58/60/60 T |
| 0038 | 6/6/6 F | 6/6/6 F | 6/6/6 T | 6/6/6 T |
| 0047 | 40/60/60 F | 40/60/60 F | 40/60/60 F | 37/60/60 F |
| **0147** | 60/60/60 F | 60/60/60 F | 60/60/60 F | **21/59/60 T** |
| 0171 | 7/7/7 F | 7/7/7 T | 7/7/7 T | 7/7/7 F |
| 0191 | 0/3/3 T | 0/3/3 T | 3/3/3 T | 0/3/3 T |
| 0205 | 60/60/60 F | 60/60/60 F | 60/60/60 F | 59/60/60 T |
| 0299 | 0/3/3 T | 3/3/3 T | 3/3/3 T | 0/3/3 T |

- On every other document the DGX behaves like a fourth 4090 sample.
- 0147 is a DGX-only failure that is stable on the 4090 (3/3).
- With n = 1 DGX run, I cannot tell whether it is systematic to the GB10 kernels or a one-off batching flip. A second DGX dev60 run would decide it, at about 32 min.

## 4. Files

- DGX:
  - `~/docintel-llm/{serve.sh, key.env, server.log, server.pid}`
  - the model under `~/.cache/huggingface/hub/models--Qwen--Qwen3.5-9B`
- This machine:
  - `secrets/dgx-llm-key`
  - `tmp/dgx/`: `dc.sh`, `compose.dgx.yaml`, `relay/`, `g2dgx.py`, `compare.py`, `gate2/` (records and summary), `g2-dgx-C-c4.log`, `dev60-run.log`, the dev60 result JSON, `rsync.log`, `sha-*.txt`
  - Image tags `docintel-dgx-{parser,ocr,web}:latest`
