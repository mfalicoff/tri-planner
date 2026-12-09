#!/usr/bin/env bash
# run.sh start|stop|seed|pw [faketime|real] [seed args...]  (loop 2 persona E: ports 8481/8482, /tmp/qaL2/e; F: 8483/8484, /tmp/qaL2/f)
source /tmp/qaL2.env
W=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
cmd=$1; shift
export TZ=UTC  # the server runs in UTC, like a small cloud host
W2=${QA_WHO:-e}; P=$([ "$W2" = f ] && echo 8483 || echo 8481)
export QA_DIR=/tmp/qaL2/$W2 TRI_PLANNER_DB=/tmp/qaL2/$W2/tri.db TRI_PLANNER_PORT=$P QA_STUB_PORT=$((P+1))
export QA_PLAN_START=${QA_PLAN_START:-2026-12-14} QA_TZ=America/Toronto
cd $W
S=docs/qa/persona-2026-12-08-loop2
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
  pw) printf 'persona-e-synthetic-pass\n' | uv run tri-planner set-password --stdin;;
esac
