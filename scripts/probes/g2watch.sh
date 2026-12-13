#!/bin/bash
# gate2 watchdog: exits when the run log is idle > 180 s or the run queue process is gone. usage: g2watch.sh <pid> <log>
while kill -0 "$1" 2>/dev/null; do
  [ $(( $(date +%s) - $(stat -c %Y "$2") )) -gt 180 ] && { echo "IDLE >180s"; exit 1; }
  sleep 5
done
echo "queue $1 exited"
