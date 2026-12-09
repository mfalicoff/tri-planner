#!/usr/bin/env bash
# day.sh "<UTC time>" [shot] : start the app at that time, sync Garmin from Settings as the athlete, print Today (persona H)
D=$(cd "$(dirname "$0")" && pwd)
$D/run.sh start "$1" >/dev/null
export QA_W=${QA_W:-1366} QA_H=${QA_H:-900} QA_NOW="$(echo "$1" | tr ' ' T)+00:00" QA_BROWSER_TZ=${QA_BROWSER_TZ:-America/Toronto}
$D/s.sh /today sync $2 2>&1 | sed -n '/^URL/,/^----/p' | head -${QA_LINES:-40}
