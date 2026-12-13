#!/usr/bin/env bash
# Work-stealing runner for the final evaluation across hosts.
# Usage: HOST=<name> EVAL_BASE_URL=... EVAL_CA_BUNDLE=... EVAL_EMAIL=... EVAL_PASSWORD=... scripts/eval_queue_runner.sh "<allowed tasks in preference order>"
# A task is claimed atomically (mv pending/<t> claimed/<t>.<host>), so no two hosts run the same dataset.
# Integrity rules (docs/evaluation/METHOD.md): one dataset wholly on one host; ablations with their own baseline on the
# same host; timing headlines (synth tests, latency, scale) only from the 4090.
set -uo pipefail
cd "$(dirname "$0")/.."
Q=${QUEUE_DIR:?}; HOST=${HOST:?}; C=${CONC:-12}; LOG=${LOG_DIR:-eval/results/logs}; mkdir -p "$LOG"
E="uv run --project eval python -m eval.run --provider local --label final-$HOST"
task_cmd() {
  case $1 in
    latency)        $E --dataset synth --split test --concurrency 1 --limit 20 --label final-latency ;;
    text_only_scan) env DATASET=synth_scan SPLIT=test eval/ablate.sh text_only --concurrency $C ;;
    ablgroup)       env DATASET=synth SPLIT=test eval/ablate.sh no_grounding --concurrency $C && env DATASET=synth SPLIT=test eval/ablate.sh no_second_reader --concurrency $C ;;
    streams)        $E --dataset streams  --split test --concurrency $C ;;
    register)       $E --dataset register --split test --concurrency $C ;;
    cord)           $E --dataset cord     --split test --concurrency $C ;;
    sroie)          $E --dataset sroie    --split test --concurrency $C ;;
    scale)          $E --dataset scale    --concurrency $C ;;
  esac
}
while :; do
  got=""
  for t in $1; do
    if mv "$Q/pending/$t" "$Q/claimed/$t.$HOST" 2>/dev/null; then got=$t; break; fi
  done
  [ -z "$got" ] && { echo "[$(date +%T)] $HOST: nothing left for me"; break; }
  echo "[$(date +%T)] $HOST start $got"
  task_cmd "$got" > "$LOG/$got.$HOST.log" 2>&1; rc=$?
  echo "[$(date +%T)] $HOST end $got rc=$rc"
  if [ $rc -eq 0 ]; then mv "$Q/claimed/$got.$HOST" "$Q/done/$got.$HOST"
  else
    # ponytail: two attempts per task across all hosts, then it waits in failed/ for a human.
    n=$(( $(cat "$Q/attempts.$got" 2>/dev/null || echo 0) + 1 )); echo $n > "$Q/attempts.$got"
    if [ $n -ge 2 ]; then mkdir -p "$Q/failed"; mv "$Q/claimed/$got.$HOST" "$Q/failed/$got"; echo "[$(date +%T)] $HOST: $got failed twice, parked in failed/"
    else mv "$Q/claimed/$got.$HOST" "$Q/pending/$got"; echo "[$(date +%T)] $HOST returned $got to the queue"; sleep 20; fi
  fi
done
