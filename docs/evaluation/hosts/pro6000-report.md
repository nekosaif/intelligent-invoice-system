# helper-host (RTX PRO 6000 Blackwell 96 GB): full copy of the frozen stack, dev60 gate, queue runner started

## Verdict: GO

- The dev60 gate PASSES under the brief's rule (the 4090's three-run range, or within 0.02 of it).
  - Inside the raw range: customer_name, invoice_date, invoice_number, supplier_name and the hallucination count (3).
  - Above the raw maximum, so they pass only on the 0.02 allowance: currency (+0.008), subtotal (+0.001), tax (+0.009), total (+0.008), line-item F1 (+0.014) and review rate (+0.016).
  - Every F1 that falls outside the range falls on the better side.
- build_id matches: `409b088033dc`. `GET /config` equals `freeze-config.json` on every key except `worker_settings_updated_at`.
- The stack is left running.
- The controller's queue runner (HOST=pro6000) was started after the gate. It claimed `scale` at 18:31:28, with order "scale sroie cord streams register". At 18:34 the run was progressing (1 live file on the stack, worker parsing pages 180+ of the 1000-page PDF, no re-claims).

## Endpoint

- https://<pro6000-lan-ip>:8643. Caddy is bound to the LAN address only.
- Root CA: `secrets/helper-caddy-root.crt` (mode 600). SHA-256 fingerprint `41:A9:2E:B6:…:20:22:0A`.
  - Caddy's `/data` is tmpfs, so a caddy restart creates a new CA. Re-copy it after any restart with `./dc.sh exec -T caddy cat /data/caddy/pki/authorities/local/root.crt`.
- Eval user: `eval@docintel.local` (admin).
  - Password generated on helper-host in `~/docintel-run/secrets/eval-password`.
  - Copied here to `$JOB/tmp/helper/eval-password` (600).

## How to stop

`ssh <user>@<host> 'cd ~/docintel-run && ./dc.sh down -v'`

- `dc.sh` = `docker compose -p docintel-helper -f compose.yaml -f compose.gpu.yaml -f compose.helper.yaml` plus the env below.
- Use `dc.sh`, not plain `docker compose -p docintel-helper down -v`. Plain compose.yaml does not know `vllm-llm`, which would keep holding about 21 GB of GPU memory.
- Order: stop the queue runner first, then the stack.
  - The runner was started with `setsid`; its process group is 897902. On this machine, kill the whole group: `kill -- -897902` (check first with `ps -o pgid= -p 897902`). This also stops its `eval.run` child, which otherwise keeps uploading.
  - Stopping mid-dataset invalidates that claim. Move `$JOB/tmp/queue/claimed/<task>.pro6000` back to `pending/<task>` by hand.

## What was done (commands)

1. **Pre-checks**
   - helper-host: 156 GB disk free, x86_64, docker 29.6.2 (containerd store). The GPU had about 26 GB in use by the sam31-env python processes.
   - LAN ingress probe: a temporary `nginx` container on <pro6000-lan-ip>:8643 returned 200 from here and was removed.
2. **Images** (`tmp/helper/ship.sh`, log `ship.log`)
   - Shipped with `nice -n19 ionice -c3 docker save <img> | ssh <user>@… docker load`, one image at a time, no rebuild.
   - TEI was pulled on helper-host by its pinned digest instead, because the local copy has no tag to save; the bytes are identical by digest.
   - The parser/ocr/web images were `docker tag`ged as `docintel-helper-{parser,ocr,web}`. Every compose call uses `--no-build`.
   - Image IDs are identical on both hosts:

| image | ID (both hosts) |
|---|---|
| docintel-core:dev (api, worker, migrate) | 1f9fc984bfb9 |
| docintel-parser / docintel-helper-parser | 4319a5d89ec4 |
| docintel-ocr / docintel-helper-ocr | 8c3ecadb41f0 |
| docintel-web / docintel-helper-web | ef653e8a6643 |
| docintel-db:dev | f8e529f9b6e6 |
| caddy:2.11.9-alpine | 003a97808e78 |
| chrislusf/seaweedfs:4.57 | ac75168c58bd |
| vllm/vllm-openai:v0.35.0 | 626d4b152473 |
| text-embeddings-inference:cpu-1.10.1 | 65757d88b73e |

3. **Repo**
   - Copied with `rsync -a` to `~/docintel-run/`, excluding `data/ node_modules .venv .superpowers/ secrets/ .git/ sbom/ .next .env`.
   - No git was used.
4. **Models** (`tmp/helper/models.sh`)
   - `rsync -aL --chmod=Da+rx,Fa+r -R refs snapshots` for Qwen3.5-9B@c2022362 and Qwen3-Embedding-0.6B@97b0c614, into a dedicated `~/docintel-hf/hub` (`HF_HUB_CACHE_HOST`). helper-host's shared HF cache was not touched.
   - sha256 of all 16 Qwen3.5-9B snapshot files matches (`tmp/helper/sha-*.txt`).
   - The RapidOCR ONNX models (PP-OCRv6 det/rec plus cls) are baked into the ocr image, so nothing was copied for them.
5. **Secrets and config**
   - `make secrets` was run on helper-host, so its secrets are fresh. Nothing was copied from this machine.
   - `dc.sh` env: `COMPOSE_PROJECT_NAME=docintel-helper EDGE_PORT=8643 EDGE_BIND=<pro6000-lan-ip> EDGE_NET_PREFIX=10.231.40 PUBLIC_ORIGIN=https://<pro6000-lan-ip>:8643 LLM_PROVIDER=local LLM_CONCURRENCY=8 LLM_GPU_UTIL=0.22 HF_HUB_CACHE_HOST=~/docintel-hf/hub`.
6. **Edge config (helper-only, outside build_id)**
   - `Caddyfile.helper` = the stock Caddyfile plus two changes: site `https://localhost:8443, https://<pro6000-lan-ip>:8443` and global `default_sni <pro6000-lan-ip>`. The stock file names only localhost, and IP clients send no SNI.
   - It is mounted by the `compose.helper.yaml` overlay (`volumes: !override`). This machine's `Caddyfile` was not edited.
7. **Bring-up**
   - `./dc.sh up -d --no-build --wait db blob`
   - `make bucket COMPOSE=./dc.sh`
   - `./dc.sh run --rm migrate` (alembic 0001→0003, dbos)
   - `./dc.sh up -d --no-build --wait`
   - All 10 services are healthy.
   - Then `make eval-user COMPOSE=./dc.sh`, and the CA was copied back.
8. **Networks**
   - edge 10.231.40.0/24. The other project networks got 172.20–172.25/16.
   - No overlap with the LAN <lan-subnet>/24 (still on enp5s0), with docker0 172.17/16, or with guacamole's 172.19/16.
   - Port 8643 is free of the existing listeners.
9. **vLLM**
   - Same flags as the 4090 (FP8 online on 262 linears with CutlassFP8ScaledMMLinearKernel, 26 left in BF16, max-model-len 32768, max-num-seqs 16, xgrammar with disable_any_whitespace, FLASH_ATTN on 35 attention layers, GDN_ATTN on the 24 linear-attention layers, as the engine log shows). The only difference is `--gpu-memory-utilization 0.22`, which is 20.9 GiB of 94.96.
   - Weights plus non-torch: 10.9 GiB. KV cache: 8.14 GiB, 229,376 tokens; the 4090 has about 7.1 GiB.
   - `nvidia-smi`: VLLM::EngineCore 20.4 GB after start and 21.0 GB under the gate's load.
   - The sam31 PIDs (3389723, 3390448, 3534341, 3537585) were not touched.
   - They were running when the gate started; I observed them once, early in the run, at 100 % util. So the gate ran on a GPU that was shared at least at the start. They had exited by 18:31.
   - Afterwards the owner stopped them. `eval/results/logs/pro6000-gpu-at-start.txt` (18:31:23) shows only our vLLM (21.5 GB), so the GPU was dedicated when the runner started.
   - The memory budget was **not** raised after the gate, so the runner uses the same settings that were gated.

## Gate: dev60 (DEV data only), helper vs the 4090's three runs

- Command, run from this machine. It is the 4090 c8 command with only label, out-dir, URL and CA changed:

  `EVAL_BASE_URL=https://<pro6000-lan-ip>:8643 EVAL_CA_BUNDLE=secrets/helper-caddy-root.crt EVAL_EMAIL=eval@docintel.local EVAL_PASSWORD=… uv run --project eval python -m eval.run --dataset synth --split dev --data-dir /tmp/dev60 --provider local --concurrency 12 --label helper-dev60-c8 --out-dir $JOB/tmp/helper`

- `/tmp/dev60/synth` is the same 60 ids as `eval/subsets/dev60.txt`.
- Result: `tmp/helper/synth-dev-local-baseline-helper-dev60-c8-20261213T122556.json`. Complete, 60/60 documents, build_id 409b088033dc, no cleanup failures.
- Afterwards the stack held 0 live files.
- Scoring: `tmp/helper/gate.py`, which applies `eval.metrics.summarize(r['documents'])` to every run. Output in `tmp/helper/gate.txt`.

| metric | 4090 runs (c4 / c8 / c8-rep) | 4090 range | helper | in range |
|---|---|---|---|---|
| F1 currency | 0.992 / 0.992 / 0.992 | 0.992..0.992 | 1.000 | yes |
| F1 customer_name | 0.946 / 0.964 / 0.946 | 0.946..0.964 | 0.964 | yes |
| F1 invoice_date | 0.817 / 0.817 / 0.817 | 0.817..0.817 | 0.817 | yes |
| F1 invoice_number | 1.000 / 1.000 / 1.000 | 1.000..1.000 | 1.000 | yes |
| F1 subtotal | 0.973 / 0.956 / 0.965 | 0.956..0.973 | 0.974 | yes |
| F1 supplier_name | 0.860 / 0.857 / 0.850 | 0.850..0.860 | 0.857 | yes |
| F1 tax | 0.974 / 0.974 / 0.974 | 0.974..0.974 | 0.983 | yes |
| F1 total | 0.992 / 0.992 / 0.992 | 0.992..0.992 | 1.000 | yes |
| line-item F1 | 0.963 / 0.966 / 0.966 | 0.963..0.966 | 0.980 | yes |
| review rate | 0.533 / 0.567 / 0.567 | 0.533..0.567 | 0.583 | yes |
| hallucination count | 2 / 2 / 3 | 2..3 | 3 | yes |
| all fields correct (info) | 0.550 / 0.533 / 0.517 | | 0.517 | |
| doc success rate (info) | 1.000 / 1.000 / 1.000 | | 1.000 | |
| failures (info) | {} / {} / {} | | {} | |
| docs/min wall (info) | 5.08 / 8.89 / 8.83 | | 11.50 | |
GATE: PASS

- docs/min (11.50) is not a timing headline: the GPU was shared with the sam31 jobs at least at the start of the gate.
- The c4 run used LLM_CONCURRENCY 4. The two c8 runs and helper used 8.

## Files

- helper-host:
  - `~/docintel-run/`: repo copy, `dc.sh`, `compose.helper.yaml`, `Caddyfile.helper`, `secrets/`
  - `~/docintel-hf/hub` (20 GB of models)
  - docker project `docintel-helper` and its volumes
- This machine:
  - `secrets/helper-caddy-root.crt`
  - `$JOB/tmp/helper/`: `ship.sh`, `models.sh`, logs, `sha-*.txt`, `gate.py`, `gate.txt`, `eval-password`, the result JSON
  - `eval/results/logs/runner-pro6000.txt` and `eval/results/logs/pro6000-gpu-at-start.txt`
- `$JOB` = the job directory on the development machine (not in the repository).
- The `docintel` dev stack received no requests and was not touched.
