#!/usr/bin/env bash
# run.sh start|stop|seed|pw [faketime|real] [seed args...]  (persona C only: ports 8935/8936, /tmp/qa355c/c)
source /tmp/qa355c.env
W=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
cmd=$1; shift
export QA_DIR=/tmp/qa355c/c TRI_PLANNER_DB=/tmp/qa355c/c/tri.db TRI_PLANNER_PORT=8935 QA_STUB_PORT=8936
export QA_PLAN_START=${QA_PLAN_START:-2026-12-14}
cd $W
S=docs/qa/persona-2026-12-09-c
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
  pw) printf 'persona-c-synthetic-pass\n' | uv run tri-planner set-password --stdin;;
esac
