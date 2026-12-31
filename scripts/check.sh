#!/usr/bin/env bash
# 离线测试：并行跑全部 tools/test_*.py，不联网、不碰 QQ。端到端测试见 scripts/e2e.sh。
cd "$(dirname "$0")/.." || exit 2
PY=${PYTHON:-.venv/bin/python}; command -v "$PY" >/dev/null || PY=python3
export PY
run_one() {
  if out=$(timeout 300 "$PY" "$1" 2>&1); then
    echo "ok  $1  — $(printf '%s\n' "$out" | grep -v '^\s*$' | tail -1)"
  else
    printf 'FAILED  %s\n%s\n' "$1" "$(printf '%s\n' "$out" | tail -25)"; return 1
  fi
}
export -f run_one
jobs=$(nproc 2>/dev/null || echo 2); [ "$jobs" -gt 4 ] && jobs=4
if printf '%s\n' tools/test_*.py | xargs -P "$jobs" -I{} bash -c 'run_one "$1"' _ {}; then
  echo "all green"
else
  echo "有测试失败，见上面的 FAILED" >&2; exit 1
fi
