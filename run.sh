#!/usr/bin/env bash
# AI 落地系统 启停脚本：./run.sh start|stop|restart|status
set -u
cd "$(dirname "$0")/backend" || exit 1
PIDFILE="../data/server.pid"
PORT="${PORT:-8099}"
mkdir -p ../data

start() {
  if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
    echo "already running: $(cat "$PIDFILE")"; return 0
  fi
  nohup python3 -m uvicorn app.main:app --host 0.0.0.0 --port "$PORT" > ../data/server.log 2>&1 &
  echo $! > "$PIDFILE"
  sleep 3
  if curl -sf "http://127.0.0.1:$PORT/api/health" > /dev/null; then
    echo "started on :$PORT pid=$(cat "$PIDFILE")"
  else
    echo "start failed, see data/server.log"; tail -20 ../data/server.log; return 1
  fi
}

stop() {
  if [ -f "$PIDFILE" ]; then
    kill "$(cat "$PIDFILE")" 2>/dev/null && echo "stopped $(cat "$PIDFILE")"
    rm -f "$PIDFILE"
  else
    echo "no pidfile"
  fi
}

case "${1:-start}" in
  start) start ;;
  stop) stop ;;
  restart) stop; sleep 1; start ;;
  status) curl -s "http://127.0.0.1:$PORT/api/health" || echo "down" ;;
  *) echo "usage: $0 start|stop|restart|status" ;;
esac
