#!/usr/bin/env bash
# stored.sh "<UTC time>" <stored.py args...> : change settings with no control yet, server stopped, at a fake time
D=$(cd "$(dirname "$0")" && pwd); source /tmp/qaL2.env
T=$1; shift
$D/run.sh stop
cd $D/../../../.. && TZ=UTC TRI_PLANNER_DB=/tmp/qaL5/h/tri.db LD_PRELOAD=$FT FAKETIME="@$T" uv run python $D/stored.py "$@" 2>&1 | grep -v "^Uninst\|^Inst\|Built\|Building"
