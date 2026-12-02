#!/usr/bin/env python3
"""box-mcp-supervisor.py — keeps the WhatsApp HTTP MCP server (main.py) running on a socket it owns.

  box-mcp-supervisor.py <host> <port> <child-pidfile> -- <command...>

* Binds host:port ONCE and passes the listening socket to the child as BOX_LISTEN_FD. While the child
  restarts, new connections wait in the kernel backlog instead of being refused, so connected
  mcp-proxy clients never see "connection refused" (which wedges them until their next request).
* Restarts the child when it exits (backoff 1s .. 30s; reset after 60s of healthy uptime).
* SIGHUP: restart the child now (used by `box-daemon.sh restart-mcp`; the port never closes).
* SIGTERM/SIGINT: stop the child (TERM, then KILL after 15s), remove pidfiles, exit 0.
Environment (including API keys) is inherited from the caller; nothing secret is put in argv or logged.
Optional policy (env; defaults = restart forever), used by the Telegram daemon so a dead key can't loop:
  BOX_SUP_STARTUP_GRACE=S    if the FIRST child (before any HUP) exits rc>0 within S seconds, exit with its rc
  BOX_SUP_NO_RESTART_RC=2,3  child exit codes that stop the supervisor instead of restarting
  BOX_SUP_MAX_FAST_FAILS=N   give up after N consecutive crashes within 60s of start
  BOX_SUP_FAILED_FILE=path   on giving up, write "kind=crashloop|startup|norestart rc=..." there (0600)
"""
import os, signal, socket, subprocess, sys, time

def log(m): print(f"=== {time.strftime('%F %T %Z')} supervisor: {m}", file=sys.stderr, flush=True)

def main():
    if len(sys.argv) < 6 or sys.argv[4] != "--":
        print(__doc__, file=sys.stderr); return 2
    host, port, pidfile, cmd = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[5:]
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, port)); sock.listen(256); sock.set_inheritable(True)
    env = dict(os.environ, BOX_LISTEN_FD=str(sock.fileno()))
    state = {"stop": False, "hup": False}
    signal.signal(signal.SIGTERM, lambda *_: state.update(stop=True))
    signal.signal(signal.SIGINT, lambda *_: state.update(stop=True))
    signal.signal(signal.SIGHUP, lambda *_: state.update(hup=True))
    grace = float(os.environ.get("BOX_SUP_STARTUP_GRACE", "0") or 0)
    no_restart = {int(x) for x in os.environ.get("BOX_SUP_NO_RESTART_RC", "").split(",") if x.strip()}
    max_fast = int(os.environ.get("BOX_SUP_MAX_FAST_FAILS", "0") or 0)
    failed_file = os.environ.get("BOX_SUP_FAILED_FILE", "")
    for k in ("BOX_SUP_STARTUP_GRACE", "BOX_SUP_NO_RESTART_RC", "BOX_SUP_MAX_FAST_FAILS", "BOX_SUP_FAILED_FILE"):
        env.pop(k, None)
    def give_up(kind, rc):
        log(f"giving up ({kind}, child rc={rc}); not restarting")
        if failed_file:
            old = os.umask(0o077)
            with open(failed_file, "w") as f: f.write(f"kind={kind}\nrc={rc}\nwhen={time.strftime('%F %T %Z')}\n")
            os.umask(old)
        try: os.unlink(pidfile)
        except OSError: pass
        return rc if rc and rc > 0 else 1
    backoff = 1; first = True; fast = 0
    while not state["stop"]:
        started = time.time()
        child = subprocess.Popen(cmd, env=env, pass_fds=(sock.fileno(),), stdin=subprocess.DEVNULL)
        with open(pidfile, "w") as f: f.write(f"{child.pid}\n")
        log(f"child started pid {child.pid} on {host}:{port}")
        while child.poll() is None and not state["stop"] and not state["hup"]:
            time.sleep(0.5)
        if child.poll() is None:  # stop or hup requested
            reason = "stop" if state["stop"] else "restart (SIGHUP)"
            child.terminate()
            try: child.wait(15)
            except subprocess.TimeoutExpired: child.kill(); child.wait()
            log(f"child pid {child.pid} stopped for {reason}")
            state["hup"] = False; backoff = 1; first = False
            continue
        rc = child.returncode; lived = time.time() - started
        if first and grace and lived < grace and rc > 0: return give_up("startup", rc)  # not for signals
        first = False
        if rc in no_restart: return give_up("norestart", rc)
        fast = fast + 1 if lived < 60 else 0
        if max_fast and fast >= max_fast: return give_up("crashloop", rc)
        if lived > 60: backoff = 1
        log(f"child pid {child.pid} exited rc={rc}; restarting in {backoff}s")
        end = time.time() + backoff
        while time.time() < end and not state["stop"] and not state["hup"]: time.sleep(0.2)
        state["hup"] = False; backoff = min(backoff * 2, 30)
    try: os.unlink(pidfile)
    except OSError: pass
    log("exiting")
    return 0

if __name__ == "__main__":
    sys.exit(main())
