#!/usr/bin/env bash
# Loopflow 例行回归:装依赖(校验打包)→ 全量测试 + 冒烟。
# 每次改造完功能后跑一遍:  ./scripts/regression.sh
# 覆盖 core / daemon / cli / mcp / 端到端 pipeline / 真 subprocess / CLI 入口。
# 可用 PYTHON=python3.12 ./scripts/regression.sh 换解释器;额外参数透传给 pytest。
set -euo pipefail
cd "$(dirname "$0")/.."
PY=${PYTHON:-python3.11}

echo "== 1/2 安装(校验打包/依赖完整,含 mcp extra)=="
"$PY" -m pip install -e ".[dev]" -q

echo "== 2/2 全量测试 + 冒烟 =="
"$PY" -m pytest -q "$@"

echo "✅ 回归通过"
