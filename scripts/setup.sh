#!/bin/bash
set -euo pipefail
PROJECT_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$PROJECT_ROOT"

if [[ ! -x .venv/bin/python ]]; then
  RESEARCH_PYTHON="${RESEARCH_PYTHON:-}"
  if [[ -z "$RESEARCH_PYTHON" ]]; then
    for candidate in python3.13 python3.12 python3; do
      if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; assert sys.version_info >= (3,12)' >/dev/null 2>&1; then
        RESEARCH_PYTHON="$(command -v "$candidate")"
        break
      fi
    done
  fi
  if [[ -z "$RESEARCH_PYTHON" ]]; then
    BUNDLED_PYTHON="$HOME/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/bin/python3"
    if [[ -x "$BUNDLED_PYTHON" ]]; then RESEARCH_PYTHON="$BUNDLED_PYTHON"; fi
  fi
  if [[ -z "$RESEARCH_PYTHON" ]]; then
    echo "需要 Python 3.12 或以上；可通过 RESEARCH_PYTHON 指定路径。" >&2
    exit 1
  fi
  "$RESEARCH_PYTHON" -m venv .venv
fi

if [[ -f requirements.lock ]]; then
  .venv/bin/python -m pip install -r requirements.lock
fi
.venv/bin/python -m pip install -e '.[dev]'
if ! command -v npm >/dev/null 2>&1; then
  echo "需要 Node.js 与 npm 才能构建界面。" >&2
  exit 1
fi
if [[ -f frontend/package-lock.json ]]; then
  npm --prefix frontend ci
else
  npm --prefix frontend install
fi
npm --prefix frontend run build
echo "依赖与界面已准备完成。运行 ./start.sh 启动本地工作台。"
