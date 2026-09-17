#!/bin/bash
set -euo pipefail
PROJECT_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$PROJECT_ROOT"
if ! docker info >/dev/null 2>&1; then
  echo "请先启动本机 Docker 服务。" >&2
  exit 1
fi
docker build --pull -f docker/analysis.Dockerfile -t research-agent-python-stats:2026-09-14 docker
echo "固定统计执行镜像已准备。运行时仍须开启只读输入、独立输出、资源限制和无网络模式。"
docker build -f docker/science.Dockerfile -t research-agent-python-sci:2026-09-15 docker
echo "科学计算沙箱镜像已准备（numpy/pandas/scipy/statsmodels/scikit-learn/matplotlib）。模型起草的代码须经研究者批准后在无网络容器中运行。"
