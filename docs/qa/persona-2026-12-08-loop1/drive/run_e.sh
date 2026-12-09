#!/usr/bin/env bash
# run.sh start|stop|seed|pw [faketime|real] [seed args...]  (loop 1 persona D: ports 8473/8474, /tmp/qaL1/e)
source /tmp/qaL1.env
W=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
cmd=$1; shift
export TZ=UTC  # the server runs in UTC, like a small cloud host
export QA_DIR=/tmp/qaL1/e TRI_PLANNER_DB=/tmp/qaL1/e/tri.db TRI_PLANNER_PORT=8473 QA_STUB_PORT=8474
export QA_PLAN_START=${QA_PLAN_START:-2026-12-14}
cd $W
S=docs/qa/persona-2026-12-08-loop1
case $cmd in
  start)
    [ -f $QA_DIR/pid ] && kill $(cat $QA_DIR/pid) 2>/dev/null && sleep 1
    if [ "$1" = real ]; then
      nohup uv run python $S/serve_with_stubs.py > $QA_DIR/server.log 2>&1 &
    else
      LD_PRELOAD=$FT FAKETIME="@$1" nohup uv run python $S/serve_with_stubs.py > $QA_DIR/server.log 2>&1 &
    fi
    echo $! > $QA_DIR/pid
    for i in $(seq 60); do curl -s -o /dev/null localhost:$TRI_PLANNER_PORT/sign-in && break; sleep 0.5; done; echo started at $1;;
  stop) [ -f $QA_DIR/pid ] && kill $(cat $QA_DIR/pid) 2>/dev/null; rm -f $QA_DIR/pid;;
  seed) t=$1; shift; if [ "$t" = real ]; then uv run python $S/seed.py "$@"; else LD_PRELOAD=$FT FAKETIME="@$t" uv run python $S/seed.py "$@"; fi;;
  pw) printf 'persona-d-synthetic-pass\n' | uv run tri-planner set-password --stdin;;
esac
