#!/bin/bash
# 启动期货量化看板（若未运行）并在浏览器打开
# 使用绝对路径，兼容 Finder 双击 .app 时的精简环境

export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

PROJECT="/Users/baiguoqiang/futures_system"
CURL="/usr/bin/curl"
LSDOF="/usr/sbin/lsof"
OPEN="/usr/bin/open"
PORT=8766
URL="http://127.0.0.1:${PORT}/"
LOG="$PROJECT/data/server.log"
LAUNCH_LOG="$PROJECT/data/launch.log"
PYTHON=""

mkdir -p "$PROJECT/data"
cd "$PROJECT" || exit 0

find_python() {
  local p
  for p in /opt/homebrew/bin/python3 /usr/bin/python3 /usr/local/bin/python3; do
    if [ -x "$p" ] && /usr/bin/arch -arm64 "$p" -c "import numpy" >/dev/null 2>&1; then
      echo "$p"
      return 0
    fi
  done
  return 1
}

PYTHON="$(find_python)" || PYTHON=""
if [ -z "$PYTHON" ]; then
  {
    echo "=== $(date '+%Y-%m-%d %H:%M:%S') launch FAILED: no arm64 python+numpy ==="
  } >>"$LAUNCH_LOG"
  /usr/bin/osascript -e 'display alert "期货量化看板" message "未找到可用的 arm64 Python（需能 import numpy）。请在终端执行: python3 -m pip install numpy" as warning' 2>/dev/null || true
  exit 0
fi

run_py() {
  /usr/bin/arch -arm64 "$PYTHON" "$@"
}

{
  echo "=== $(date '+%Y-%m-%d %H:%M:%S') launch ==="
  echo "PWD=$PWD"
  echo "PATH=$PATH"
  echo "PYTHON=$PYTHON"
} >>"$LAUNCH_LOG"

notify() {
  /usr/bin/osascript -e "display notification \"$2\" with title \"$1\"" 2>/dev/null || true
}

alert() {
  /usr/bin/osascript -e "display alert \"$1\" message \"$2\" as warning buttons {\"OK\"} default button \"OK\"" 2>/dev/null || true
}

health_ok() {
  "$CURL" -sf --max-time 3 "${URL}api/health" >/dev/null 2>&1
}

api_ready() {
  health_ok && "$CURL" -sf --max-time 3 "${URL}api/position-stops" >/dev/null 2>&1
}

port_in_use() {
  "$LSDOF" -ti ":$PORT" >/dev/null 2>&1
}

worker_running() {
  /usr/bin/pgrep -f "$PROJECT/src/data_worker.py" >/dev/null 2>&1
}

start_worker() {
  if worker_running; then
    echo "[launch] 数据采集器已在运行" | tee -a "$LAUNCH_LOG"
    return 0
  fi
  echo "[launch] 启动数据采集器 (天勤 Worker)..." | tee -a "$LAUNCH_LOG"
  nohup env PYTHONUNBUFFERED=1 /usr/bin/arch -arm64 "$PYTHON" "$PROJECT/src/data_worker.py" >>"$PROJECT/data/worker.log" 2>&1 &
  local i
  for i in $(/usr/bin/seq 1 30); do
    if worker_running; then
      echo "[launch] 数据采集器已就绪 (${i}s)" | tee -a "$LAUNCH_LOG"
      return 0
    fi
    sleep 1
  done
  echo "[launch] 数据采集器启动超时" | tee -a "$LAUNCH_LOG"
  return 1
}

start_server() {
  echo "[launch] 启动看板服务 ($PYTHON arm64)..." | tee -a "$LAUNCH_LOG"
  nohup /usr/bin/arch -arm64 "$PYTHON" "$PROJECT/dashboard/server.py" --host 127.0.0.1 --port "$PORT" >>"$LOG" 2>&1 &
  local i
  for i in $(/usr/bin/seq 1 20); do
    if health_ok; then
      echo "[launch] 看板已就绪 (${i}s)" | tee -a "$LAUNCH_LOG"
      return 0
    fi
    sleep 1
  done
  echo "[launch] 看板启动超时" | tee -a "$LAUNCH_LOG"
  tail -8 "$LOG" >>"$LAUNCH_LOG" 2>/dev/null || true
  return 1
}

static_newer_than_server() {
  local static_mtime server_start
  static_mtime=$(/usr/bin/stat -f %m "$PROJECT/dashboard/static/app.js" 2>/dev/null || echo 0)
  server_start=$(/usr/bin/cat "$PROJECT/data/.server_started_at" 2>/dev/null || echo 0)
  [ "$static_mtime" -gt "$server_start" ]
}

restart_server() {
  echo "[launch] 重启看板 ${PORT}（静态资源或代码已更新）" | tee -a "$LAUNCH_LOG"
  "$LSDOF" -ti ":$PORT" | /usr/bin/xargs kill -9 2>/dev/null || true
  sleep 1
  start_server
}

if api_ready; then
  if static_newer_than_server; then
    start_worker || true
    restart_server || alert "期货量化看板" "看板重启失败，请查看 data/server.log"
  else
    echo "[launch] 看板已在运行" | tee -a "$LAUNCH_LOG"
    start_worker || true
    notify "期货量化看板" "看板已在运行，正在打开浏览器"
  fi
elif health_ok || port_in_use; then
  echo "[launch] 看板进程过旧或无响应，重启 ${PORT}" | tee -a "$LAUNCH_LOG"
  "$LSDOF" -ti ":$PORT" | /usr/bin/xargs kill -9 2>/dev/null || true
  sleep 1
  start_worker || true
  start_server || alert "期货量化看板" "看板启动失败，请查看 data/server.log 与 data/launch.log"
else
  start_worker || true
  start_server || alert "期货量化看板" "看板启动失败，请查看 data/server.log 与 data/launch.log"
fi

OPEN_URL="${URL}?_=$(/bin/date +%s)"
"$OPEN" "$OPEN_URL" 2>>"$LAUNCH_LOG" || true
exit 0
