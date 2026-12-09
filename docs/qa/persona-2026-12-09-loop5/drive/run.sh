#!/usr/bin/env bash
# run.sh start <unix time|real> | stop | seed <unix time|real> <seed args...> | pw   (loop 5 persona H: ports 8597/8598, /tmp/qaL5/h)
source /tmp/qaL2.env
export TRI_PLANNER_JOBS=${QA_JOBS:-1}  # background jobs on: syncs, forecast, evening re-plan, sends
W=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
cmd=$1; shift
export TZ=UTC  # the server runs in UTC, like a small cloud host
export QA_DIR=${QA_DIR:-/tmp/qaL5/h} TRI_PLANNER_DB=${TRI_PLANNER_DB:-/tmp/qaL5/h/tri.db} TRI_PLANNER_PORT=8597 QA_STUB_PORT=8598
export QA_PLAN_START=${QA_PLAN_START:-2026-12-14}
cd $W
S=docs/qa/persona-2026-12-09-loop5
case $cmd in
  start)
    [ -f $QA_DIR/pid ] && kill $(cat $QA_DIR/pid) 2>/dev/null && sleep 1
    if [ "$1" = real ]; then
      nohup uv run python $S/serve_with_stubs.py >> $QA_DIR/server.log 2>&1 &
    else
      LD_PRELOAD=$FT FAKETIME="@$1" nohup uv run python $S/serve_with_stubs.py >> $QA_DIR/server.log 2>&1 &
    fi
    echo $! > $QA_DIR/pid
    for i in $(seq 60); do curl -s -o /dev/null localhost:$TRI_PLANNER_PORT/sign-in && break; sleep 0.5; done; echo started at $1;;
  stop) [ -f $QA_DIR/pid ] && kill $(cat $QA_DIR/pid) 2>/dev/null; rm -f $QA_DIR/pid;;
  seed) t=$1; shift; if [ "$t" = real ]; then uv run python $S/seed.py "$@"; else LD_PRELOAD=$FT FAKETIME="@$t" uv run python $S/seed.py "$@"; fi;;
  pw) printf 'persona-h-synthetic-pass\n' | uv run tri-planner set-password --stdin;;
esac
