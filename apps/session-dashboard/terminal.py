"""Run Claude Code and Codex in a private tmux server and relay one attached client to the browser."""
import fcntl
import os
from pathlib import Path
import re
import secrets
import selectors
import shutil
import struct
import subprocess
import termios

SERVER = "session-dashboard"
CONFIG = Path(__file__).resolve().with_name("tmux.conf")
PROVIDERS = ("claude", "codex")
NAME = re.compile(r"sd-(claude|codex)-[0-9a-f]{8}")
SESSION_ID = re.compile(r"[0-9A-Za-z][0-9A-Za-z_-]{0,199}")
FRAME_HEADER = struct.Struct(">cI")
MAX_FRAME = 65536
# Candidates from the live registries outrank hook records, which can be stale.
REGISTRY_RANK = 1 << 62


def tmux(*args):
    return subprocess.run(
        ["tmux", "-L", SERVER, "-f", str(CONFIG), *args],
        capture_output=True, text=True, timeout=10,
    )


def provider_of(name):
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError("端末の指定が不正です。")
    return name.split("-")[1]


def process_table():
    """Map every pid to (parent pid, resident memory in KiB)."""
    table = {}
    page_kib = os.sysconf("SC_PAGE_SIZE") // 1024
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
            table[int(entry.name)] = (int(fields[1]), int(fields[21]) * page_kib)
        except (OSError, IndexError, ValueError):
            continue
    return table


def process_tree(root, table):
    """Return root and every descendant that is still in the table."""
    children = {}
    for pid, (parent, _) in table.items():
        children.setdefault(parent, []).append(pid)
    tree, pending = set(), [root]
    while pending:
        pid = pending.pop()
        if pid in tree:
            continue
        tree.add(pid)
        pending.extend(children.get(pid, ()))
    return tree


def match_session(provider, tree, candidates):
    """Pick the session whose CLI process runs inside the pane's process tree."""
    found = [
        (rank, session_id) for candidate_provider, session_id, pid, rank in candidates
        if candidate_provider == provider and pid in tree
    ]
    return max(found)[1] if found else None


def terminals(candidates=()):
    """List the dashboard's terminals with their memory use and, when known, the session they run."""
    result = tmux("list-panes", "-a", "-F", "#{session_name}\t#{pane_pid}\t#{pane_current_path}\t#{session_created}")
    if result.returncode != 0:
        return []
    table = None
    listed, seen = [], set()
    for line in result.stdout.splitlines():
        try:
            name, pid, cwd, created = line.split("\t")
            provider = provider_of(name)
            pid, created = int(pid), int(created)
        except ValueError:
            continue
        if name in seen:
            continue
        seen.add(name)
        table = table or process_table()
        tree = process_tree(pid, table)
        session_id = match_session(provider, tree, candidates)
        listed.append({
            "name": name, "provider": provider, "cwd": cwd, "created": created * 1000,
            "memoryKb": sum(table[member][1] for member in tree if member in table),
            "session": [provider, session_id] if session_id else None,
        })
    return sorted(listed, key=lambda item: item["created"])


def start(provider, cwd, resume=None):
    if provider not in PROVIDERS:
        raise ValueError("製品の指定が不正です。")
    if not isinstance(cwd, str) or not cwd.startswith("/") or not Path(cwd).is_dir():
        raise ValueError("ディレクトリが見つかりません。")
    command = [provider]
    if resume is not None:
        if not isinstance(resume, str) or not SESSION_ID.fullmatch(resume):
            raise ValueError("セッションの指定が不正です。")
        command += ["--resume", resume] if provider == "claude" else ["resume", resume]
    if shutil.which(provider) is None:
        raise RuntimeError(f"{provider} コマンドが見つかりません。")
    name = f"sd-{provider}-{secrets.token_hex(4)}"
    result = tmux("new-session", "-d", "-s", name, "-c", cwd, "-x", "200", "-y", "50", "--", *command)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "tmux を起動できません。")
    return name


def kill(name):
    provider_of(name)
    result = tmux("kill-session", "-t", f"={name}")
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "端末が見つかりません。")


def window_size(cols, rows):
    return min(max(int(cols), 10), 500), min(max(int(rows), 5), 200)


def set_size(master, cols, rows):
    cols, rows = window_size(cols, rows)
    fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


def apply_frames(buffer, master):
    """Apply complete frames from the dashboard: I = keyboard input, R = new size."""
    while len(buffer) >= FRAME_HEADER.size:
        kind, length = FRAME_HEADER.unpack_from(buffer)
        if length > MAX_FRAME:
            raise ValueError("Frame is too large")
        end = FRAME_HEADER.size + length
        if len(buffer) < end:
            break
        payload = buffer[FRAME_HEADER.size:end]
        buffer = buffer[end:]
        if kind == b"I":
            os.write(master, payload)
        elif kind == b"R" and length == 4:
            set_size(master, *struct.unpack(">HH", payload))
    return buffer


def relay(connection, name, cols, rows):
    """Attach a tmux client to a pseudo terminal and pass bytes both ways until either side closes."""
    provider_of(name)
    if tmux("has-session", "-t", f"={name}").returncode != 0:
        raise RuntimeError("端末が見つかりません。")
    master, slave = os.openpty()
    try:
        set_size(master, cols, rows)
        # `setsid -c` makes the pseudo terminal the client's controlling terminal, so resizing reaches tmux.
        process = subprocess.Popen(
            ["setsid", "-c", "tmux", "-L", SERVER, "-f", str(CONFIG), "-u", "attach-session", "-t", f"={name}"],
            stdin=slave, stdout=slave, stderr=slave, close_fds=True,
            env={**os.environ, "TERM": "xterm-256color"},
        )
    finally:
        os.close(slave)
    try:
        connection.sendall(b'{"result": true}\n')
        buffer = b""
        with selectors.DefaultSelector() as selector:
            selector.register(master, selectors.EVENT_READ, "terminal")
            selector.register(connection, selectors.EVENT_READ, "dashboard")
            while True:
                for key, _ in selector.select():
                    if key.data == "terminal":
                        try:
                            data = os.read(master, 65536)
                        except OSError:
                            return
                        if not data:
                            return
                        connection.sendall(data)
                    else:
                        chunk = connection.recv(65536)
                        if not chunk:
                            return
                        buffer = apply_frames(buffer + chunk, master)
    finally:
        os.close(master)
        # Detaching leaves the session running in the tmux server.
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def frame(kind, payload):
    return FRAME_HEADER.pack(kind, len(payload)) + payload


def send_input(connection, text):
    data = text.encode("utf-8")
    for start_at in range(0, len(data), MAX_FRAME):
        connection.sendall(frame(b"I", data[start_at:start_at + MAX_FRAME]))


def send_resize(connection, cols, rows):
    cols, rows = window_size(cols, rows)
    connection.sendall(frame(b"R", struct.pack(">HH", cols, rows)))

