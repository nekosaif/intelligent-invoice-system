#!/bin/bash
# gate2 server swap: stop <old>, start <new> via /tmp/g2serve.sh <new> <util> <flag>, wait for /health (<= 10 min)
set -e
docker stop "$1" >/dev/null; docker rm "$1" >/dev/null
bash /tmp/g2serve.sh "$2" "$3" "$4" >/dev/null
for i in $(seq 120); do curl -sf http://127.0.0.1:58001/health >/dev/null && { echo "healthy after $((i*5))s"; nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader; exit 0; }
  docker inspect -f '{{.State.Running}}' "$2" | grep -q true || { docker logs --tail 30 "$2"; exit 1; }; sleep 5; done
echo "not healthy"; exit 1
