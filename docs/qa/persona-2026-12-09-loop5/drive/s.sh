#!/usr/bin/env bash
# s.sh <path> <snippet file or code> [shot] : run one snippet as persona H (QA_NOW, QA_PHONE, QA_ZOOM, QA_SCHEME from the caller)
source /tmp/qaL2.env
D=$(cd "$(dirname "$0")" && pwd)
export QA_BROWSER_TZ=${QA_BROWSER_TZ:-America/Toronto}
code=$2; [ -f "$D/snippets/$2.snippet" ] && code="@$D/snippets/$2.snippet"
cd "$D/../.." && uv run python "$D/step.py" h "$1" "$code" $3
