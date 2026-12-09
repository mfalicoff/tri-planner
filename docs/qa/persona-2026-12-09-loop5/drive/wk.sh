#!/usr/bin/env bash
# wk.sh <monday> [shot] : print a Week page compactly (persona H; QA_NOW from the caller)
D=$(cd "$(dirname "$0")" && pwd)
export QA_W=${QA_W:-1366} QA_H=${QA_H:-900} QA_BROWSER_TZ=${QA_BROWSER_TZ:-America/Toronto}
$D/s.sh /week/$1 "${3:-}" $2 2>&1 | sed -n '/^URL/,/^----/p' | tr '\n' '~' | sed 's/~\t~/ | /g; s/~~/\n/g' | tr '~' ' '
