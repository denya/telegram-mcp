#!/usr/bin/env bash
# box-daemon.sh {start|stop|status|restart} [--test]
# Singleton manager for the ONE telegram-mcp process allowed to hold the Telegram auth key.
# The daemon serves MCP over streamable HTTP on 127.0.0.1:$PORT/mcp; agents reach it through
# box-bridge.sh (stdio <-> HTTP). Never prints secrets or session contents.
#   --test  : plumbing test daemon (no Telegram connection, fake creds) on $BOX_TG_TEST_PORT (8766)
set -u
umask 077
REPO=/workspace/mcp/telegram-mcp
S=/workspace/mcp/sessions/telegram
SESSION_FILE=$S/denyamsk.string
PY=$REPO/.venv/bin/python
WBS=/home/box/bin/with-box-secrets
EXPOSED='read-only+send_message,reply_to_message,save_draft,mark_as_read,send_file'
ALLOWED_ROOTS="/workspace:$S/files"
DENIED_ROOTS="/workspace/mcp:/workspace/.sandignore"
TEST=0; for a in "$@"; do [ "$a" = "--test" ] && TEST=1; done
FORCE=0; for a in "$@"; do [ "$a" = "--force" ] && FORCE=1; done
if [ $TEST = 1 ]; then
  PORT=${BOX_TG_TEST_PORT:-8766}; RT=/tmp/telegram-mcp-test; mkdir -p -m 700 $RT
  LOG=$RT/daemon.log; PIDF=$RT/daemon.pid; LOCK=$RT/daemon.lock; RUNLOCK=$RT/daemon.run.lock; FAILED=$RT/daemon.failed
else
  PORT=${BOX_TG_PORT:-8765}
  LOG=$S/daemon.log; PIDF=$S/daemon.pid; LOCK=$S/daemon.lock; RUNLOCK=$S/daemon.run.lock; FAILED=$S/daemon.failed
fi
START_TIMEOUT=${BOX_TG_START_TIMEOUT:-60}
SUP=$REPO/box-mcp-supervisor.py
SUPF=$(dirname "$PIDF")/daemon-supervisor.pid
# The daemon runs under box-mcp-supervisor.py: it owns 127.0.0.1:$PORT (clients queue while the daemon restarts),
# restarts it after a crash, and gives up (writes $FAILED) on a startup failure, exit 2/3, or 3 fast crashes, so a
# dead key can never loop. Exactly one Telethon connection: the supervisor always waits for the old child to exit
# before starting a new one, and box_daemon_main.py holds the run lock for its whole life.
RETRY_COOLDOWN=120   # seconds to refuse restarts after a non-auth failure

msg(){ printf 'telegram-daemon: %s\n' "$*" >&2; }
port_up(){ (exec 3<>/dev/tcp/127.0.0.1/$PORT) 2>/dev/null; }
ready(){ curl -s -o /dev/null -m 3 "http://127.0.0.1:$PORT/" 2>/dev/null; }   # the daemon itself answers (not just the socket)
sup_pid(){ local p; p=$(cat "$SUPF" 2>/dev/null) || return 1
  [ -n "$p" ] && kill -0 "$p" 2>/dev/null && tr '\0' ' ' </proc/$p/cmdline 2>/dev/null | grep -q box-mcp-supervisor.py && echo "$p"; }
runlock_free(){ ( exec 7>>"$RUNLOCK"; flock -n 7 ) 2>/dev/null; }
daemon_pid(){
  local p; p=$(cat "$PIDF" 2>/dev/null) || return 1
  [ -n "$p" ] && kill -0 "$p" 2>/dev/null && tr '\0' ' ' </proc/$p/cmdline 2>/dev/null | grep -q box_daemon_main.py && echo "$p"
}
log_prep(){
  mkdir -p -m 700 "$(dirname "$LOG")"
  if [ -f "$LOG" ] && [ "$(stat -c %s "$LOG")" -gt 5242880 ]; then mv -f "$LOG" "$LOG.1"; chmod 600 "$LOG.1"; fi
  touch "$LOG"; chmod 600 "$LOG"
}

do_start(){
  exec 9>>"$LOCK"; chmod 600 "$LOCK"
  flock -w 90 9 || { msg "timed out waiting for the start lock"; return 1; }
  local p; p=$(sup_pid)
  if [ -n "$p" ]; then
    for _ in $(seq 1 "$START_TIMEOUT"); do ready && { msg "running (supervisor $p, daemon $(cat "$PIDF" 2>/dev/null), 127.0.0.1:$PORT)"; return 0; }; kill -0 "$p" 2>/dev/null || break; sleep 1; done
    msg "supervisor $p alive but daemon not answering on $PORT"; return 1
  fi
  p=$(daemon_pid)   # legacy unsupervised daemon: keep it ("restart" migrates it)
  if [ -n "$p" ]; then
    for _ in $(seq 1 "$START_TIMEOUT"); do port_up && { msg "running (pid $p, UNSUPERVISED, 127.0.0.1:$PORT)"; return 0; }; kill -0 "$p" 2>/dev/null || break; sleep 1; done
    port_up && return 0
    msg "daemon pid $p alive but port $PORT not answering"; return 1
  fi
  if port_up; then msg "port $PORT busy but not by our daemon; refusing"; return 1; fi
  if [ -f "$FAILED" ] && [ $FORCE = 0 ]; then
    local kind age; kind=$(sed -n 's/^kind=//p' "$FAILED"); age=$(( $(date +%s) - $(stat -c %Y "$FAILED") ))
    if [ "$kind" = auth ]; then msg "previous start failed with an AUTH error (dead/unauthorized key). Run box-login.sh (or start --force)."; return 1; fi
    if [ $age -lt $RETRY_COOLDOWN ]; then msg "previous start failed ${age}s ago (kind=$kind); cooling down. See $LOG or use --force."; return 1; fi
  fi
  if [ $TEST = 0 ] && [ ! -s "$SESSION_FILE" ]; then msg "no session string at $SESSION_FILE; run box-login.sh"; return 1; fi
  [ -x "$PY" ] || { msg "missing $PY (run box-restore.sh)"; return 1; }
  [ -f "$SUP" ] || { msg "missing $SUP (run box-restore.sh)"; return 1; }
  runlock_free || { msg "run lock $RUNLOCK still held (a daemon is exiting?); refusing to start a second Telegram connection"; return 1; }
  log_prep
  local mark; mark=$(wc -l <"$LOG")
  echo "=== $(date '+%F %T %Z') start (port $PORT$( [ $TEST = 1 ] && echo ', TEST mode'))" >>"$LOG"
  local -a envs=(MCP_HOST=127.0.0.1 MCP_PORT="$PORT" TELEGRAM_EXPOSED_TOOLS="$EXPOSED" TELEGRAM_ALLOWED_ROOTS="$ALLOWED_ROOTS" TELEGRAM_DENIED_ROOTS="$DENIED_ROOTS" TELEGRAM_ALLOW_SERVER_ROOTS_FALLBACK=1 TELEGRAM_ROOTS_TIMEOUT_SECONDS=3
                 BOX_TG_RUN_LOCK="$RUNLOCK" BOX_TG_SESSION_FILE="$SESSION_FILE" PYTHONUNBUFFERED=1
                 BOX_SUP_STARTUP_GRACE=$START_TIMEOUT BOX_SUP_NO_RESTART_RC=2,3 BOX_SUP_MAX_FAST_FAILS=3 BOX_SUP_FAILED_FILE="$FAILED")
  # incoming-message feed for the event relay (box-setup/event-relay): settled bursts -> jsonl, private non-bot chats only
  [ $TEST = 0 ] && envs+=(TELEGRAM_EVENT_FEED=1 TELEGRAM_EVENT_FEED_FILE="$S/incoming_feed.jsonl")
  local -a sup=(/usr/bin/python3 "$SUP" 127.0.0.1 "$PORT" "$PIDF" --)
  if [ $TEST = 1 ]; then
    (cd "$REPO" && exec setsid env "${envs[@]}" BOX_TG_TEST_NO_CONNECT=1 "${sup[@]}" "$PY" "$REPO/box_daemon_main.py" </dev/null >>"$LOG" 2>&1 9>&-) &
  else
    (cd "$REPO" && exec setsid env -u TELEGRAM_SESSION_STRING -u TELEGRAM_SESSION_NAME "${envs[@]}" "${sup[@]}" "$WBS" TELEGRAM_API_ID TELEGRAM_API_HASH -- "$PY" "$REPO/box_daemon_main.py" </dev/null >>"$LOG" 2>&1 9>&-) &
  fi
  local np=$!; echo "$np" >"$SUPF"; chmod 600 "$SUPF"
  for _ in $(seq 1 "$START_TIMEOUT"); do
    if ready; then rm -f "$FAILED"; chmod 600 "$PIDF" 2>/dev/null; msg "started (supervisor $np, daemon $(cat "$PIDF" 2>/dev/null), 127.0.0.1:$PORT)"; return 0; fi
    kill -0 "$np" 2>/dev/null || break
    sleep 1
  done
  local tail_new; tail_new=$(tail -n +"$((mark+1))" "$LOG")
  if kill -0 "$np" 2>/dev/null; then msg "daemon did not open port $PORT within ${START_TIMEOUT}s; stopping it"; kill "$np" 2>/dev/null; fi
  rm -f "$PIDF" "$SUPF"
  local kind=other
  grep -qiE 'AuthKey|AUTH_KEY|not authorized|SessionRevoked|SessionExpired|Unauthorized|UserDeactivated' <<<"$tail_new" && kind=auth
  grep -q 'holds the run lock\|already holds this Telegram' <<<"$tail_new" && kind=lock
  printf 'kind=%s\nwhen=%s\n' "$kind" "$(date '+%F %T %Z')" >"$FAILED"; chmod 600 "$FAILED"
  msg "start FAILED (kind=$kind); see $LOG"
  return 1
}

do_stop(){
  local sp; sp=$(sup_pid)
  if [ -n "$sp" ]; then   # supervisor TERMs the daemon (Telethon disconnects) and waits for it
    kill -TERM "$sp" 2>/dev/null
    for _ in $(seq 1 30); do kill -0 "$sp" 2>/dev/null || break; sleep 1; done
    kill -0 "$sp" 2>/dev/null && { kill -KILL "$sp" 2>/dev/null; msg "killed supervisor $sp"; } || msg "stopped supervisor $sp"
    rm -f "$SUPF"
  fi
  local p; p=$(daemon_pid)
  if [ -z "$p" ]; then rm -f "$PIDF"; wait_runlock; msg "daemon not running"; return 0; fi
  kill -TERM "$p" 2>/dev/null
  for _ in $(seq 1 15); do kill -0 "$p" 2>/dev/null || break; sleep 1; done
  kill -0 "$p" 2>/dev/null && { kill -KILL "$p" 2>/dev/null; msg "killed pid $p"; } || msg "stopped pid $p"
  rm -f "$PIDF"
  echo "=== $(date '+%F %T %Z') stop (pid $p)" >>"$LOG" 2>/dev/null
  wait_runlock
}
wait_runlock(){ for _ in $(seq 1 20); do runlock_free && return 0; sleep 1; done; msg "WARNING: run lock still held after stop"; return 1; }
do_restart(){
  local sp old; sp=$(sup_pid)
  if [ -n "$sp" ]; then   # port stays open; supervisor waits for the old daemon to exit before starting the new one
    old=$(cat "$PIDF" 2>/dev/null); kill -HUP "$sp"
    for _ in $(seq 1 60); do [ "$(cat "$PIDF" 2>/dev/null)" != "$old" ] && break; sleep 0.5; done
    for _ in $(seq 1 "$START_TIMEOUT"); do ready && { msg "restarted (supervisor $sp, daemon $(cat "$PIDF"))"; return 0; }; kill -0 "$sp" 2>/dev/null || break; sleep 1; done
    msg "restart via supervisor failed; see $LOG"; return 1
  fi
  do_stop; do_start
}

do_status(){
  local p sp; p=$(daemon_pid); sp=$(sup_pid)
  if [ -n "$p" ] && port_up; then echo "running pid=$p $([ -n "$sp" ] && echo "supervisor=$sp" || echo UNSUPERVISED) url=http://127.0.0.1:$PORT/mcp"; rc=0
  elif [ -n "$p" ]; then echo "starting pid=$p (port $PORT not up yet)"; rc=1
  else echo "stopped"; rc=3; fi
  [ -f "$FAILED" ] && echo "last failure: $(tr '\n' ' ' <"$FAILED")"
  [ $TEST = 0 ] && { [ -s "$SESSION_FILE" ] && echo "session string: present ($(stat -c %s "$SESSION_FILE") B)" || echo "session string: MISSING"; }
  return $rc
}

case "${1:-}" in
  start) do_start ;;
  stop) do_stop ;;
  restart) do_restart ;;
  status) do_status ;;
  *) echo "usage: $0 {start|stop|status|restart} [--test] [--force]" >&2; exit 2 ;;
esac
