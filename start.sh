#!/bin/bash
set -euo pipefail
PROJECT_ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$PROJECT_ROOT"
if [[ ! -x .venv/bin/python || ! -f frontend/dist/index.html ]]; then
  echo "请先运行 ./scripts/setup.sh 安装依赖并构建界面。" >&2
  exit 1
fi
RESEARCH_PORT="${RESEARCH_AGENT_PORT:-8765}"
echo "科研 Agent 工作台：http://127.0.0.1:$RESEARCH_PORT"
echo "关闭浏览器不会停止任务；按 Ctrl+C 停止本地服务。"
exec .venv/bin/python -m uvicorn server.app:app --host 127.0.0.1 --port "$RESEARCH_PORT"
