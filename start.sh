#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_DIR="${ROOT_DIR}/.run"
BACKEND_LOG="${RUN_DIR}/backend.log"
FRONTEND_LOG="${RUN_DIR}/frontend.log"
BACKEND_PID_FILE="${RUN_DIR}/backend.pid"
FRONTEND_PID_FILE="${RUN_DIR}/frontend.pid"

BACKEND_PORT=5050
FRONTEND_PORT=3000
BACKEND_PYTHON="/opt/anaconda3/envs/giant/bin/python"

mkdir -p "${RUN_DIR}"

is_pid_running() {
  local pid="$1"
  if [[ -z "${pid}" ]]; then
    return 1
  fi
  kill -0 "${pid}" >/dev/null 2>&1
}

read_pid_file() {
  local file="$1"
  if [[ -f "${file}" ]]; then
    tr -d ' \n\r' < "${file}"
  fi
}

stop_by_pidfile() {
  local file="$1"
  local name="$2"
  local pid
  pid="$(read_pid_file "${file}")"
  if is_pid_running "${pid}"; then
    echo "Stopping ${name} (pid ${pid})..."
    kill "${pid}" >/dev/null 2>&1 || true
    sleep 0.5
    if is_pid_running "${pid}"; then
      kill -9 "${pid}" >/dev/null 2>&1 || true
    fi
  fi
  rm -f "${file}"
}

free_port() {
  local port="$1"
  local pids
  pids="$(lsof -ti :"${port}" 2>/dev/null || true)"
  if [[ -n "${pids}" ]]; then
    echo "Port ${port} occupied, killing: ${pids}"
    # shellcheck disable=SC2086
    kill -9 ${pids} >/dev/null 2>&1 || true
  fi
}

start_backend() {
  local pid
  pid="$(read_pid_file "${BACKEND_PID_FILE}")"
  if is_pid_running "${pid}"; then
    echo "Backend already running (pid ${pid})"
    return
  fi
  free_port "${BACKEND_PORT}"
  echo "Starting backend on :${BACKEND_PORT} ..."
  (
    cd "${ROOT_DIR}/backend"
    HTTP_PROXY="" HTTPS_PROXY="" nohup "${BACKEND_PYTHON}" -c "
from app import create_app, socketio
app = create_app()
socketio.run(app, host='127.0.0.1', port=${BACKEND_PORT}, debug=False, allow_unsafe_werkzeug=True)
" > "${BACKEND_LOG}" 2>&1 &
    echo $! > "${BACKEND_PID_FILE}"
  )
}

start_frontend() {
  local pid
  pid="$(read_pid_file "${FRONTEND_PID_FILE}")"
  if is_pid_running "${pid}"; then
    echo "Frontend already running (pid ${pid})"
    return
  fi
  free_port "${FRONTEND_PORT}"
  echo "Starting frontend on :${FRONTEND_PORT} ..."
  (
    cd "${ROOT_DIR}/frontend"
    HTTP_PROXY="" HTTPS_PROXY="" nohup npx vite --host 127.0.0.1 > "${FRONTEND_LOG}" 2>&1 &
    echo $! > "${FRONTEND_PID_FILE}"
  )
}

status() {
  local bpid fpid
  bpid="$(read_pid_file "${BACKEND_PID_FILE}")"
  fpid="$(read_pid_file "${FRONTEND_PID_FILE}")"
  if is_pid_running "${bpid}"; then
    echo "Backend : running (pid ${bpid})  http://127.0.0.1:${BACKEND_PORT}"
  else
    echo "Backend : stopped"
  fi
  if is_pid_running "${fpid}"; then
    echo "Frontend: running (pid ${fpid})  http://127.0.0.1:${FRONTEND_PORT}"
  else
    echo "Frontend: stopped"
  fi
  echo "Logs:"
  echo "  ${BACKEND_LOG}"
  echo "  ${FRONTEND_LOG}"
}

start_all() {
  start_backend
  sleep 1
  start_frontend
  sleep 1
  status
}

stop_all() {
  stop_by_pidfile "${BACKEND_PID_FILE}" "backend"
  stop_by_pidfile "${FRONTEND_PID_FILE}" "frontend"
  # Fallback cleanup by port in case pid files are stale
  free_port "${BACKEND_PORT}"
  free_port "${FRONTEND_PORT}"
  echo "Stopped."
}

cmd="${1:-start}"
case "${cmd}" in
  start) start_all ;;
  stop) stop_all ;;
  restart) stop_all; start_all ;;
  status) status ;;
  *)
    echo "Usage: $0 {start|stop|restart|status}"
    exit 1
    ;;
esac
