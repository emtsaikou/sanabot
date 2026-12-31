#!/usr/bin/env bash
# 端到端测试：用 tools/test.config.json 启动 bot，再用假的 OneBot 客户端发一遍指令（约 1 分半）。
cd "$(dirname "$0")/.." || exit 2
PY=${PYTHON:-.venv/bin/python}; command -v "$PY" >/dev/null || PY=python3
clean() { rm -rf tools/test-*.json tools/test-sched.db* tools/test-exports; }
clean                                   # 上次留下的数据会让用例假失败
MOCK_PORT=$("$PY" -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
export MOCK_PORT
log=$(mktemp)
"$PY" main.py -c tools/test.config.json --port "$MOCK_PORT" >"$log" 2>&1 & bot=$!
trap 'kill -INT $bot 2>/dev/null; wait $bot 2>/dev/null' EXIT
for _ in $(seq 50); do
  "$PY" -c "import socket; socket.create_connection(('127.0.0.1', $MOCK_PORT), 1).close()" 2>/dev/null && break
  sleep 0.2
done
"$PY" tools/mock_onebot.py; rc=$?
kill -INT $bot 2>/dev/null; wait $bot 2>/dev/null; trap - EXIT
if grep -q Traceback "$log"; then echo "bot 日志里有异常：$log" >&2; rc=1; fi
if [ $rc -eq 0 ]; then clean; rm -f "$log"; else echo "bot 日志：$log" >&2; fi
exit $rc
