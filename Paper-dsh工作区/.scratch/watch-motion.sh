#!/usr/bin/env bash
OUT="$1"
: > "$OUT"
for i in $(seq 1 60); do
  ts=$(date '+%H:%M:%S')
  line=$(curl -s --max-time 1 http://127.0.0.1:8231/api/state 2>/dev/null | python3 -c "
import json,sys
try:
  d=json.load(sys.stdin)
  l=[m.get('presentPosition') for m in d['roles']['leader']['motors']]
  f=[m.get('presentPosition') for m in d['roles']['follower']['motors']]
  print('leader',l,'follower',f)
except Exception as e:
  print('ERR',e)
" 2>/dev/null)
  echo "$ts $line" >> "$OUT"
  sleep 0.5
done
echo "DONE" >> "$OUT"
