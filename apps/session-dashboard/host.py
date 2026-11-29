"""Allow the container to manage existing Codex history over a private UNIX socket."""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import selectors
import signal
import socketserver
import subprocess
import threading
import time

from state import ROOT, database, start_time

SOCKET = ROOT / "codex.sock"
METHODS = {"thread/list", "thread/turns/list", "thread/name/set", "thread/delete", "thread/unarchive"}
RATE_LIMIT_WINDOWS = {300: "5h", 10_080: "1w"}


class Codex:
    def __init__(self):
        self.process = None
        self.request_id = 0
        self.lock = threading.Lock()
        self.buffer = b""

    def stop(self):
        if self.process is None:
            return
        process, self.process = self.process, None
        self.buffer = b""
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        process.stdin.close()
        process.stdout.close()

    def call(self, method, params):
        with self.lock:
            if self.process is None or self.process.poll() is not None:
                self.stop()
                self.process = subprocess.Popen(
                    ["codex", "app-server", "--listen", "stdio://"],
                    cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, bufsize=0,
                )
                try:
                    self.exchange("initialize", {
                        "clientInfo": {"name": "local-session-dashboard", "version": "1.0"},
                    })
                    self.send({"method": "initialized"})
                except Exception:
                    self.stop()
                    raise
            try:
                return self.exchange(method, params)
            except (OSError, TimeoutError, EOFError, ValueError):
                self.stop()
                raise

    def send(self, message):
        self.process.stdin.write(json.dumps(message).encode() + b"\n")

    def exchange(self, method, params):
        self.request_id += 1
        request_id = self.request_id
        self.send({"id": request_id, "method": method, "params": params})
        deadline = time.monotonic() + 15
        with selectors.DefaultSelector() as selector:
            selector.register(self.process.stdout, selectors.EVENT_READ)
            while time.monotonic() < deadline:
                while b"\n" in self.buffer:
                    line, _, self.buffer = self.buffer.partition(b"\n")
                    reply = json.loads(line)
                    if reply.get("id") == request_id and ("result" in reply or "error" in reply):
                        if "error" in reply:
                            error = reply["error"]
                            detail = f"JSON-RPC {error['code']}: {error['message']}"
                            if "data" in error:
                                detail += "\n" + json.dumps(error["data"], ensure_ascii=False, indent=2)
                            raise RuntimeError(detail)
                        return reply.get("result")
                if not selector.select(max(0, deadline - time.monotonic())):
                    break
                chunk = self.process.stdout.read(65536)
                if not chunk:
                    raise EOFError("Codex App Server stopped")
                self.buffer += chunk
        raise TimeoutError("Codex App Server timed out")


def pending_choice(path):
    pending = set()
    try:
        with Path(path).open("rb") as stream:
            size = stream.seek(0, os.SEEK_END)
            if size > 256 * 1024:
                stream.seek(size - 256 * 1024)
                stream.readline()
            else:
                stream.seek(0)
            for line in stream:
                try:
                    record = json.loads(line)
                    kind, payload = record.get("type"), record.get("payload", {})
                    item_type = payload.get("type")
                    call = payload.get("call_id")
                    if kind == "event_msg" and item_type in {"task_started", "task_complete", "turn_aborted"}:
                        pending.clear()
                    if kind != "response_item" or not call:
                        continue
                    if item_type == "function_call" and payload.get("name") == "request_user_input":
                        pending.add(call)
                    elif item_type == "function_call_output":
                        pending.discard(call)
                except (ValueError, TypeError, AttributeError):
                    continue
    except OSError:
        return False
    return bool(pending)


def activity():
    with database() as conn:
        rows = conn.execute("SELECT * FROM activity WHERE open=1").fetchall()
        rollouts = dict(conn.execute(
            "SELECT r.id,r.path FROM codex_rollouts r JOIN activity a ON a.id=r.id "
            "WHERE a.provider='codex' AND a.open=1 AND a.phase='processing'"
        ))
    opened = {
        (row["provider"], row["id"]) for row in rows
        if row["pid"] is None or (
            row["process_start"] is not None and start_time(row["pid"]) == row["process_start"]
        )
    }
    # Claude publishes a process registry, including sessions opened before
    # the dashboard hooks were installed.
    claude_config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    for entry in (claude_config / "sessions").glob("*.json"):
        try:
            record = json.loads(entry.read_text())
            pid = int(record["pid"])
            if start_time(pid) and Path(f"/proc/{pid}/comm").read_text().strip() == "claude":
                opened.add(("claude", record["sessionId"]))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    current_codex = os.environ.get("CODEX_THREAD_ID")
    if current_codex:
        opened.add(("codex", current_codex))
    choices = [
        session_id for session_id, path in rollouts.items()
        if ("codex", session_id) in opened and pending_choice(path)
    ]
    return {"open": list(opened), "codexChoices": choices}


def codex_rate_limits(client):
    result = client.call("account/rateLimits/read", None)
    snapshot = (result.get("rateLimitsByLimitId") or {}).get("codex") or result["rateLimits"]
    windows = {}
    for key in ("primary", "secondary"):
        window = snapshot.get(key)
        if window and (duration := RATE_LIMIT_WINDOWS.get(window.get("windowDurationMins"))):
            windows[duration] = {"usedPercent": window["usedPercent"], "resetsAt": window.get("resetsAt")}
    return {"observedAt": int(time.time()), "windows": windows}


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(25)
        try:
            request = json.loads(self.rfile.readline(64 * 1024))
            method = request["method"]
            if method == "local/ping":
                result = True
            elif method == "local/capabilities":
                result = ["rate-limits"]
            elif method == "local/activity":
                result = activity()
            elif method == "local/rate-limits":
                result = codex_rate_limits(self.server.usage_codex)
            elif method in METHODS:
                params = request["params"]
                if not isinstance(params, dict):
                    raise ValueError("Invalid parameters")
                result = self.server.codex.call(method, params)
            else:
                raise ValueError("Unsupported method")
            response = {"result": result}
        except (OSError, ValueError, RuntimeError, KeyError, EOFError) as error:
            response = {"error": str(error)}
        with contextlib.suppress(OSError):
            self.wfile.write(json.dumps(response).encode() + b"\n")


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


def main():
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (ROOT / "bridge.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        SOCKET.unlink(missing_ok=True)
        with Server(str(SOCKET), Handler) as server:
            SOCKET.chmod(0o600)
            server.codex = Codex()
            server.usage_codex = Codex()

            def stop(*_):
                raise SystemExit

            signal.signal(signal.SIGTERM, stop)
            (ROOT / "bridge.pid").write_text(f"{os.getpid()}\n")
            try:
                server.serve_forever()
            finally:
                server.codex.stop()
                server.usage_codex.stop()
                SOCKET.unlink(missing_ok=True)
                (ROOT / "bridge.pid").unlink(missing_ok=True)


if __name__ == "__main__":
    main()
