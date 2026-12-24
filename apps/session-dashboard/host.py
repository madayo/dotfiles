"""Allow the container to manage existing Codex history over a private UNIX socket."""
import contextlib
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import selectors
import signal
import socketserver
import subprocess
import sys
import threading
import time

from codex_loaded import deletion_locks, loaded_threads
import terminal
from state import ROOT, cli_process, database, start_time

SOCKET = ROOT / "codex.sock"
METHODS = {"thread/list", "thread/turns/list", "thread/name/set", "thread/delete"}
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


def activity(launcher=None):
    launcher_thread = None
    if launcher is not None:
        thread_id, pid, started = launcher
        if start_time(pid) == started:
            launcher_thread = thread_id
    with database() as conn:
        rows = conn.execute("SELECT * FROM activity WHERE open=1").fetchall()
        rollouts = dict(conn.execute(
            "SELECT r.id,r.path FROM codex_rollouts r JOIN activity a ON a.id=r.id "
            "WHERE a.provider='codex' AND a.open=1 AND a.phase='processing'"
        ))
        if launcher_thread and conn.execute(
            "SELECT 1 FROM activity WHERE provider='codex' AND id=? AND open=0", (launcher_thread,)
        ).fetchone():
            launcher_thread = None
    opened = set()
    candidates = []
    for row in rows:
        if row["pid"] is None:
            opened.add((row["provider"], row["id"]))
        elif row["process_start"] is not None and start_time(row["pid"]) == row["process_start"]:
            opened.add((row["provider"], row["id"]))
            candidates.append((row["provider"], row["id"], row["pid"], row["changed"]))
    # Claude publishes a process registry, including sessions opened before
    # the dashboard hooks were installed.
    claude_config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    claude_sessions = []
    for entry in (claude_config / "sessions").glob("*.json"):
        try:
            record = json.loads(entry.read_text())
            pid = int(record["pid"])
            started = start_time(pid)
            # procStart rejects a record left behind by a process whose PID was reused.
            if (started and record.get("procStart") in (None, started)
                    and Path(f"/proc/{pid}/comm").read_text().strip() == "claude"):
                opened.add(("claude", record["sessionId"]))
                candidates.append(("claude", record["sessionId"], pid, terminal.REGISTRY_RANK))
                # Background sessions are managed separately and are not shown before their history exists.
                if record.get("kind", "interactive") == "interactive":
                    # The conversation file appears only after the first saved entry.
                    claude_sessions.append({
                        key: record.get(key)
                        for key in ("sessionId", "cwd", "status", "name", "nameSource", "startedAt")
                    })
        except (OSError, ValueError, KeyError, TypeError):
            continue
    if launcher_thread:
        opened.add(("codex", launcher_thread))
    choices = [
        session_id for session_id, path in rollouts.items()
        if ("codex", session_id) in opened and pending_choice(path)
    ]
    # One scan of the process table serves both the memory of every open session and the terminals.
    # A failure here must not take the rest of the activity down: the memory is left out and the terminals become unknown.
    try:
        table = terminal.process_table()
        memory = terminal.session_memory(candidates, table)
        terminals = terminal.terminals(candidates, table)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        # None tells the dashboard that the list is unknown, which is not the same as no terminals.
        memory, terminals = [], None
    return {"open": list(opened), "codexChoices": choices, "claudeSessions": claude_sessions,
            "codexDeletionLocks": sorted(deletion_locks()), "terminals": terminals, "memory": memory}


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
            if method == "term/attach":
                params = request["params"]
                # The connection now carries the terminal's bytes, so it stays open until either side closes.
                self.connection.settimeout(None)
                # A failure before the reply goes to the dashboard as an error; after it, relay ends the stream itself.
                terminal.relay(self.connection, params["name"], params["cols"], params["rows"])
                return
            if method == "local/ping":
                result = True
            elif method == "local/capabilities":
                result = ["rate-limits", "codex-loaded", "claude-loaded", "codex-loaded-created-at"]
            elif method == "local/version":
                result = self.server.version
            elif method == "local/activity":
                result = activity(self.server.launcher)
            elif method == "local/codex-loaded":
                result = loaded_threads()
            elif method == "local/rate-limits":
                result = codex_rate_limits(self.server.usage_codex)
            elif method == "term/start":
                params = request["params"]
                result = {"name": terminal.start(params["provider"], params["cwd"], params.get("resume"))}
            elif method == "term/exists":
                result = terminal.exists(request["params"]["name"])
            elif method == "term/kill":
                terminal.kill(request["params"]["name"])
                result = True
            elif method in METHODS:
                params = request["params"]
                if not isinstance(params, dict):
                    raise ValueError("Invalid parameters")
                result = self.server.codex.call(method, params)
            else:
                raise ValueError("Unsupported method")
            response = {"result": result}
        except (OSError, ValueError, RuntimeError, KeyError, EOFError, subprocess.SubprocessError) as error:
            response = {"error": str(error)}
        with contextlib.suppress(OSError):
            self.wfile.write(json.dumps(response).encode() + b"\n")


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


def source_version():
    directory = Path(__file__).resolve().parent
    return {
        name: sha256((directory / name).read_bytes()).hexdigest()
        for name in ("host.py", "state.py", "codex_loaded.py", "terminal.py", "tmux.conf")
    }


def launch():
    launcher = []
    if os.environ.get("CODEX_THREAD_ID"):
        # Resolve the caller before detaching from the CLI's process tree.
        pid, started = cli_process("codex")
        if pid is not None and started is not None:
            launcher = [str(pid), started]
    os.execvp("setsid", ["setsid", "-f", sys.executable, __file__, *launcher])


def main(launcher):
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (ROOT / "bridge.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        SOCKET.unlink(missing_ok=True)
        with Server(str(SOCKET), Handler) as server:
            SOCKET.chmod(0o600)
            server.version = source_version()
            server.launcher = launcher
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
    if sys.argv[1:] == ["--launch"]:
        launch()
    elif len(sys.argv) == 3 and (thread_id := os.environ.get("CODEX_THREAD_ID")):
        main((thread_id, int(sys.argv[1]), sys.argv[2]))
    else:
        main(None)
