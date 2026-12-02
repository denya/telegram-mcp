#!/usr/bin/env python3
"""Singleton HTTP daemon entrypoint for telegram-mcp on the Grok Bot box.

Exactly ONE process may hold the Telegram auth key. This launcher:
  * takes an exclusive, non-blocking flock on BOX_TG_RUN_LOCK (exits 3 if held);
  * reads the string session from BOX_TG_SESSION_FILE into this process's
    environment only (never argv, never the parent's environment, never logs);
  * redacts the session string from anything written to stdout/stderr;
  * runs telegram-mcp's own runner with MCP_TRANSPORT=http on MCP_HOST:MCP_PORT.

BOX_TG_TEST_NO_CONNECT=1: plumbing test mode. Uses a throw-away empty file
session and fake API credentials, never connects to Telegram, and serves the
same (filtered) tool list over HTTP so the bridge can be tested without a key.
"""
import fcntl
import os
import sys

RUN_LOCK = os.environ.get("BOX_TG_RUN_LOCK", "/workspace/mcp/sessions/telegram/daemon.run.lock")
SESSION_FILE = os.environ.get("BOX_TG_SESSION_FILE", "/workspace/mcp/sessions/telegram/denyamsk.string")
TEST = os.environ.get("BOX_TG_TEST_NO_CONNECT") == "1"
os.umask(0o077)


class _Redactor:
    def __init__(self, stream, secrets):
        self._s, self._secrets = stream, [x for x in secrets if x and len(x) >= 16]

    def write(self, data):
        for x in self._secrets:
            if x in data:
                data = data.replace(x, "<redacted-session>")
        return self._s.write(data)

    def __getattr__(self, name):
        return getattr(self._s, name)


def main():
    lock_fh = open(RUN_LOCK, "a")
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("box-daemon: another telegram-mcp daemon holds the run lock; exiting", file=sys.stderr)
        sys.exit(3)
    lock_fh.seek(0); lock_fh.truncate(); lock_fh.write(f"pid={os.getpid()}\n"); lock_fh.flush()

    os.environ.pop("TELEGRAM_SESSION_NAME", None)
    for k in [k for k in os.environ if k.startswith(("TELEGRAM_SESSION_STRING", "TELEGRAM_SESSION_NAME_"))]:
        os.environ.pop(k, None)
    secrets = []
    if TEST:
        import tempfile
        d = tempfile.mkdtemp(prefix="tg-test-")
        os.environ["TELEGRAM_SESSION_NAME"] = os.path.join(d, "fake")
        os.environ["TELEGRAM_API_ID"] = "1"
        os.environ["TELEGRAM_API_HASH"] = "0" * 32
    else:
        try:
            with open(SESSION_FILE, "r", encoding="utf-8") as f:
                s = f.read().strip()
        except OSError as e:
            print(f"box-daemon: cannot read session file ({type(e).__name__}); run box-login.sh", file=sys.stderr)
            sys.exit(2)
        if not s:
            print("box-daemon: session file is empty; run box-login.sh", file=sys.stderr)
            sys.exit(2)
        os.environ["TELEGRAM_SESSION_STRING"] = s
        secrets.append(s)
    secrets += [os.environ.get("TELEGRAM_API_HASH", "")]
    sys.stdout = _Redactor(sys.stdout, secrets)
    sys.stderr = _Redactor(sys.stderr, secrets)

    os.environ["MCP_TRANSPORT"] = "http"
    os.environ.setdefault("MCP_HOST", "127.0.0.1")
    os.environ.setdefault("MCP_PORT", "8765")
    sys.argv = [sys.argv[0]]

    if not TEST:
        from telegram_mcp.runner import main as tg_main
        tg_main()
        return
    # Test mode: same tool filtering as runner.main(), but serve without connecting.
    import asyncio
    from telegram_mcp import runtime as rt
    from telegram_mcp import runner
    rt._apply_file_extension_overrides()
    hidden = rt._apply_exposed_tools_mode()
    print(f"box-daemon TEST mode: no Telegram connection; {len(hidden)} tool(s) hidden; serving http on "
          f"{os.environ['MCP_HOST']}:{os.environ['MCP_PORT']}", file=sys.stderr)
    asyncio.run(runner._serve("http"))


if __name__ == "__main__":
    main()
