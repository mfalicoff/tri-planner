#!/usr/bin/env bash
# run.sh start <faketime|real> | stop | pw   — persona B's throwaway instance (port 8591, stub 8592)
source /tmp/qa355-b9.env
W=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
cmd=$1; shift
export QA_DIR=/tmp/qa355-b9 TRI_PLANNER_DB=/tmp/qa355-b9/tri.db TRI_PLANNER_PORT=8591 QA_STUB_PORT=8592
cd $W
case $cmd in
  start)
    [ -f $QA_DIR/pid ] && kill $(cat $QA_DIR/pid) 2>/dev/null && sleep 1
    if [ "$1" = real ]; then
      nohup uv run python docs/qa/persona-2026-12-09-b/serve_with_stubs.py > $QA_DIR/server.log 2>&1 &
    else
      LD_PRELOAD=$FT FAKETIME="@$1" nohup uv run python docs/qa/persona-2026-12-09-b/serve_with_stubs.py > $QA_DIR/server.log 2>&1 &
    fi
    echo $! > $QA_DIR/pid
    for i in $(seq 40); do curl -s -o /dev/null localhost:$TRI_PLANNER_PORT/sign-in && break; sleep 0.5; done; echo started at $1;;
  stop) kill $(cat $QA_DIR/pid) 2>/dev/null; rm -f $QA_DIR/pid;;
  pw) printf 'persona-b-synthetic-pass\n' | uv run tri-planner set-password --stdin;;
esac
