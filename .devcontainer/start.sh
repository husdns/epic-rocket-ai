#!/usr/bin/env bash
# Starts the site in the background when the Codespace starts. Log: /tmp/epic.log
cd "$(dirname "$0")/.." || exit 1
if curl -s -o /dev/null http://127.0.0.1:8000/healthz; then echo "EPIC ROCKET AI is already running"; exit 0; fi
setsid nohup uvicorn app.main:app --host 0.0.0.0 --port 8000 > /tmp/epic.log 2>&1 < /dev/null &
for i in $(seq 1 60); do
  curl -s -o /dev/null http://127.0.0.1:8000/healthz && { echo "EPIC ROCKET AI is running on port 8000 (open the Ports tab)"; exit 0; }
  sleep 1
done
echo "The site did not start; see /tmp/epic.log"; tail -20 /tmp/epic.log
