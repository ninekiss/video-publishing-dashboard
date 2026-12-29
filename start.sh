#!/usr/bin/env bash
# 一键启动 Web 工作台（Git Bash / Linux / macOS）；--no-open 只启动不打开浏览器
set -e
cd "$(dirname "$0")"

OPEN_FLAG="--open"
if [ "${1:-}" = "--no-open" ]; then OPEN_FLAG=""; fi

# 1) 查找 Python：优先项目虚拟环境，其次 PATH 中所有 python，选第一个依赖齐全的
cands=()
for c in ".venv/Scripts/python.exe" ".venv/bin/python" "venv/Scripts/python.exe" "venv/bin/python"; do
  if [ -x "$c" ]; then cands+=("$c"); fi
done
while IFS= read -r line; do
  if [ -n "$line" ] && [ -x "$line" ]; then cands+=("$line"); fi
done < <(which -a python python3 2>/dev/null || true)

PY=""
PY_READY=""
for c in "${cands[@]}"; do
  if "$c" -c "import uvicorn, fastapi, playwright, yaml, ruamel.yaml" >/dev/null 2>&1; then
    PY="$c"; PY_READY=1; break
  fi
  if [ -z "$PY" ] && "$c" -c "import sys" >/dev/null 2>&1; then
    PY="$c"
  fi
done

if [ -z "$PY" ]; then
  echo "[错误] 未找到 Python 3.10+，请先安装并加入 PATH"
  exit 1
fi

# 2) 依赖检查：选中的解释器缺依赖时自动安装
if [ -z "$PY_READY" ]; then
  echo "[提示] 检测到缺少运行依赖，正在为 $PY 自动安装 ..."
  "$PY" -m pip install playwright PyYAML ruamel.yaml fastapi uvicorn --disable-pip-version-check -q
fi

# 3) 若服务已在运行，直接打开浏览器
if "$PY" -c "import socket,sys;from publisher.config import load_config,resolve_web_bind;h,p=resolve_web_bind(load_config());s=socket.socket();s.settimeout(0.5);sys.exit(0 if s.connect_ex(('127.0.0.1',p))==0 else 1)" >/dev/null 2>&1; then
  echo "Web 工作台已在运行，正在打开浏览器 ..."
  if [ -n "$OPEN_FLAG" ]; then
    "$PY" -c "import webbrowser;from publisher.config import load_config,resolve_web_bind;h,p=resolve_web_bind(load_config());webbrowser.open(f'http://127.0.0.1:{p}')"
  fi
  exit 0
fi

# 4) 启动 Web 工作台（端口取 config.yaml 的 web.port）
echo "正在启动 Web 工作台 ..."
exec "$PY" -m publisher web $OPEN_FLAG
