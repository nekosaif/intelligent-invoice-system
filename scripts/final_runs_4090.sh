#!/usr/bin/env bash
# Final held-out evaluation runs on the RTX 4090 (frozen pipeline; see docs/evaluation/METHOD.md).
# One run at a time so every timing comes from a quiet GPU. Logs: $LOG_DIR/<step>.log
set -uo pipefail
cd "$(dirname "$0")/.."
export EVAL_CA_BUNDLE=$PWD/secrets/caddy-root.crt EVAL_EMAIL=${EVAL_EMAIL:-eval@docintel.local} EVAL_PASSWORD=${EVAL_PASSWORD:-$(cat secrets/eval-password)}
LOG_DIR=${LOG_DIR:-eval/results/logs}; mkdir -p "$LOG_DIR"
C=${CONC:-12}
run() { local name=$1; shift; echo "[$(date +%T)] start $name"; "$@" > "$LOG_DIR/$name.log" 2>&1; local rc=$?; echo "[$(date +%T)] end $name rc=$rc"; }
E="uv run --project eval python -m eval.run --provider local"
run synth_test        $E --dataset synth      --split test --concurrency $C --label final
run synth_scan_test   $E --dataset synth_scan --split test --concurrency $C --label final
run latency           $E --dataset synth      --split test --concurrency 1 --limit 20 --label final-latency
run streams_test      $E --dataset streams    --split test --concurrency $C --label final
run register_test     $E --dataset register   --split test --concurrency $C --label final
run abl_no_grounding      env DATASET=synth SPLIT=test eval/ablate.sh no_grounding --concurrency $C
run abl_no_second_reader  env DATASET=synth SPLIT=test eval/ablate.sh no_second_reader --concurrency $C
run abl_text_only_scan    env DATASET=synth_scan SPLIT=test eval/ablate.sh text_only --concurrency $C
run scale_1000        $E --dataset scale --concurrency $C --label final
echo "[$(date +%T)] all done"
