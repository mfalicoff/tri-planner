#!/usr/bin/env bash
# s.sh <who> <path> <snippet name> [shot] : run one snippet as the persona (QA_NOW, QA_BROWSER_TZ from the caller)
source /tmp/qaL2.env
D=$(cd "$(dirname "$0")" && pwd)
export QA_BROWSER_TZ=${QA_BROWSER_TZ:-America/Toronto}
code=$3; [ -f "$D/snippets/$3.snippet" ] && code="@$D/snippets/$3.snippet"
cd "$D/../.." && uv run python "$D/step.py" "$1" "$2" "$code" $4
