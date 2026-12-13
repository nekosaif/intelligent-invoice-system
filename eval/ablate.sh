#!/usr/bin/env bash
# Usage: eval/ablate.sh <ablation> [--switch-only] [extra run.py args]
#   ablation: none | no_grounding | no_second_reader | text_only | rapidocr | paddleocr_vl | local
# Restarts ONLY the worker with the env override, waits for /healthz and /config to show it, runs eval.run with a label,
# then restores the worker (no override). --switch-only proves the switch (and restores) without running anything.
# Fails (non-zero, nothing run) unless /config shows the expected settings within about a minute, with a
# worker_settings_updated_at newer than the worker container's start (a row left by the previous worker can show the
# expected value by coincidence). Freshness is skipped, and said so, only when docker cannot report the start time.
# The worker is recreated with the SAME compose files the running stack was started with, read from the running worker
# container's labels (com.docker.compose.project.config_files / working_dir). Only when no worker container runs does it
# fall back to compose.yaml, plus compose.gpu.yaml when GPU=1. After the restore it requires /config's provider to equal the
# one it had before the run, and fails loudly if not (a worker left on another provider would bill or fail every extraction).
# Env: EVAL_BASE_URL EVAL_CA_BUNDLE EVAL_EMAIL EVAL_PASSWORD, GPU=1 (fallback only), DATASET (synth) SPLIT (test) LIMIT (unset=all).
set -euo pipefail
cd "$(dirname "$0")/.."
abl=${1:?ablation}; shift || true
switch_only=0; [ "${1:-}" = --switch-only ] && { switch_only=1; shift; }
base=${EVAL_BASE_URL:-https://localhost:8443}; ca=${EVAL_CA_BUNDLE:-secrets/caddy-root.crt}
# the compose files of the running stack, from the worker container's labels
labels=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.config_files"}}|{{index .Config.Labels "com.docker.compose.project.working_dir"}}' "$(docker compose ps -q worker 2>/dev/null | head -n1)" 2>/dev/null || true)
files=()
if [[ "$labels" == *'|'* && -n "${labels%%|*}" ]]; then
  IFS=, read -ra cf <<< "${labels%%|*}"
  for f in "${cf[@]}"; do files+=(-f "$f"); done
  [ -n "${labels#*|}" ] && files=(--project-directory "${labels#*|}" "${files[@]}")
  echo "compose files of the running worker: ${labels%%|*}"
else
  files=(-f compose.yaml); [ "${GPU:-0}" = 1 ] && files+=(-f compose.gpu.yaml)
  echo "no running worker to read compose files from; using ${files[*]}" >&2
fi
config_provider() { env -u PYTHONPATH uv run --project eval python -c 'from eval.client import Api; a = Api(); a.login(); print(a.config().get("provider", ""))'; }
provider_before=$(config_provider) || provider_before=""
[ -n "$provider_before" ] || { echo "cannot read /config provider before the run: nothing changed" >&2; exit 1; }
case $abl in
  none)             env_lines=(); expect=(extract_send_images=ocr_pages second_reader=always grounding_mode=on); run_abl=none ;;
  no_grounding)     env_lines=(GROUNDING_MODE=off EVAL_MODE=true); expect=(grounding_mode=off); run_abl=no_grounding ;;
  no_second_reader) env_lines=(SECOND_READER=off); expect=(second_reader=off); run_abl=no_second_reader ;;
  text_only)        env_lines=(EXTRACT_SEND_IMAGES=never); expect=(extract_send_images=never); run_abl=text_only ;;  # eval.run refuses it on text-layer datasets (a no-op there)
  text_image)       env_lines=(EXTRACT_SEND_IMAGES=always); expect=(extract_send_images=always); run_abl=text_image ;;
  rapidocr)         env_lines=(OCR_ENGINE=rapidocr); expect=(ocr_engine=rapidocr); run_abl=none ;;
  paddleocr_vl)     env_lines=(OCR_ENGINE=paddleocr_vl LLM_GPU_UTIL=0.62 LLM_CONCURRENCY=2); expect=(ocr_engine=paddleocr_vl); run_abl=none
                    echo "paddleocr_vl needs: GPU=1 and the vl-reader profile up (see compose.gpu.yaml header); vllm-llm must run at 0.62" >&2 ;;
  local)            env_lines=(LLM_PROVIDER=local); expect=(provider=local); run_abl=none ;;
  *) echo "unknown ablation $abl" >&2; exit 2 ;;
esac
envf=$(mktemp); trap 'rm -f "$envf"' EXIT
printf '%s\n' "${env_lines[@]}" > "$envf"
restore() {
  local rc=0 p=""
  echo "restoring worker (no override)"
  docker compose "${files[@]}" up -d --no-deps worker || rc=1
  # the restored worker republishes /config at startup: wait for the provider it had before
  for i in $(seq 30); do p=$(config_provider 2>/dev/null) || p=""; [ "$p" = "$provider_before" ] && break; sleep 2; done
  if [ "$p" != "$provider_before" ]; then
    echo "ERROR: worker provider is '${p:-unreadable}' after restore, was '$provider_before'. Fix it before using the stack (recreate the worker with its original compose files)." >&2
    rc=1
  fi
  return $rc
}
if [ ${#env_lines[@]} -gt 0 ]; then
  EVAL_ABL_ENV=$envf docker compose "${files[@]}" -f eval/compose.ablation.yaml up -d --no-deps --force-recreate worker
else
  docker compose "${files[@]}" up -d --no-deps --force-recreate worker
fi
trap 'rc=$?; rm -f "$envf"; trap - EXIT; restore || rc=$?; exit $rc' EXIT
for i in $(seq 60); do curl -sf --cacert "$ca" "$base/api/v1/healthz" >/dev/null && break; sleep 2; done
# the worker serves no HTTP: confirm the env inside the container, and /config when it exists
for l in "${env_lines[@]}"; do
  sleep 2; docker compose "${files[@]}" exec -T worker printenv "${l%%=*}" | grep -qx "${l#*=}" || { echo "worker env ${l} not applied" >&2; exit 1; }
done
echo "worker env ok: ${env_lines[*]:-(none)}"
# /config is the row the worker publishes at startup: poll until it shows the expected values and its
# worker_settings_updated_at is newer than this worker's start (core round CE1 adds the field; without it the check refuses).
worker_at=$(docker inspect -f '{{.State.StartedAt}}' "$(docker compose "${files[@]}" ps -q worker)" 2>/dev/null || true)
ok=0
for i in $(seq 30); do
  if WORKER_AT=$worker_at env -u PYTHONPATH uv run --project eval python - "${expect[@]}" <<'PY'
import os, sys
from eval.client import Api
from eval.run import check_switch
a = Api(); a.login(); c = a.config()
w = os.environ.get("WORKER_AT", "").strip() or None
fresh = all([check_switch(c, *kv.split("=", 1), worker_started_at=w) for kv in sys.argv[1:]])
print("/config ok:", " ".join(sys.argv[1:]), "| freshness", "checked" if fresh else "NOT checked (worker start time unreadable)")
PY
  then ok=1; break; fi
  sleep 2
done
[ $ok = 1 ] || { echo "/config never showed ${expect[*]} from this worker: not running" >&2; exit 1; }
[ $switch_only = 1 ] && exit 0
args=(--dataset "${DATASET:-synth}" --split "${SPLIT:-test}" --provider local --ablation "$run_abl" --label "$abl")
[ "$abl" = rapidocr ] && args+=(--ocr rapidocr); [ "$abl" = paddleocr_vl ] && args+=(--ocr paddleocr_vl)
[ -n "${LIMIT:-}" ] && args+=(--limit "$LIMIT")
env -u PYTHONPATH uv run --project eval python -m eval.run "${args[@]}" "$@"
