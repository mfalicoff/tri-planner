#!/usr/bin/env bash
# run.sh start|stop|seed <persona a|b> [faketime] [seed args...]
source /tmp/qa355a3.env
W=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
cmd=$1; who=$2; shift 2
export QA_DIR=/tmp/qa355a3/$who TRI_PLANNER_DB=/tmp/qa355a3/$who/tri.db
if [ $who = a ]; then export TRI_PLANNER_PORT=8555 QA_STUB_PORT=8556; else export TRI_PLANNER_PORT=8565 QA_STUB_PORT=8566; fi
cd $W
case $cmd in
  start)
    [ -f $QA_DIR/pid ] && kill $(cat $QA_DIR/pid) 2>/dev/null && sleep 1
    if [ "$1" = real ]; then
      nohup uv run python docs/qa/persona-2026-12-09-a/serve_with_stubs.py > $QA_DIR/server.log 2>&1 &
    else
      LD_PRELOAD=$FT FAKETIME="@$1" nohup uv run python docs/qa/persona-2026-12-09-a/serve_with_stubs.py > $QA_DIR/server.log 2>&1 &
    fi
    echo $! > $QA_DIR/pid
    for i in $(seq 40); do curl -s -o /dev/null localhost:$TRI_PLANNER_PORT/sign-in && break; sleep 0.5; done; echo started $who at $1;;
  stop) kill $(cat $QA_DIR/pid) 2>/dev/null; rm -f $QA_DIR/pid;;
  seed) t=$1; shift; if [ "$t" = real ]; then uv run python docs/qa/persona-2026-12-09-a/seed.py "$@"; else LD_PRELOAD=$FT FAKETIME="@$t" uv run python docs/qa/persona-2026-12-09-a/seed.py "$@"; fi;;
  pw) printf 'persona-a-synthetic-pass\n' | uv run tri-planner set-password --stdin;;
esac
