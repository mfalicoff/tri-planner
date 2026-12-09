#!/usr/bin/env bash
# ff.sh <drive dir> <day>... : for each day, record what the athlete did since the last day (seed.py done), then open Today at 7:00 and sync (persona G)
D=$1; shift
for d in "$@"; do
  $D/run.sh seed "$d 07:00:00" done 2>&1 | tail -1
  QA_LINES=8 $D/day.sh "$d 07:00:00" | sed -n '3,6p' | tr '\n' ' '; echo
done
