#!/usr/bin/env bash
# icu.sh : the intervals.icu stub's calendar now (what the watch will show) and how many calls it got (persona H)
L=/tmp/qaL5/h/icu.jsonl
echo "calls: $(wc -l < $L)  POST $(grep -c '"POST"' $L)  PUT $(grep -c '"PUT"' $L)  DELETE $(grep -c '"DELETE"' $L)"
curl -s localhost:8598/api/v1/athlete/0/events | uv run python -c "
import json,sys
ev=json.load(sys.stdin)
for e in sorted(ev, key=lambda e: e.get('start_date_local','')): print(' ', e.get('start_date_local'), e.get('type'), e.get('name'), e.get('moving_time'), e.get('external_id'))
print('events:', len(ev))"
