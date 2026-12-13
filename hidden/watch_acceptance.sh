#!/bin/bash
for i in $(seq 1 24); do
  OUT=$(~/workspace/build-support/ssh-thinkpad.sh 'ssh -i ~/.ssh/scout_windows_ed25519 -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=10 User@192.168.40.103 "powershell -NoProfile -ExecutionPolicy Bypass -File Downloads\\accept_check.ps1"' 2>/dev/null)
  echo "--- poll $i $(date +%H:%M:%S)"; echo "$OUT"
  DONE=$(echo "$OUT" | grep -c "main:rtsp/\|main:mjpeg/\|main:snapshot/")
  if [ "$DONE" -ge 6 ]; then echo "ACCEPTANCE-COMPLETE"; break; fi
  sleep 300
done
