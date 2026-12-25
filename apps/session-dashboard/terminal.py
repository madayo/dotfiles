"""Run Claude Code and Codex in a private tmux server."""
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess

SERVER = "session-dashboard"
CONFIG = Path(__file__).resolve().with_name("tmux.conf")
PROVIDERS = ("claude", "codex")
NAME = re.compile(r"sd-(claude|codex)-[0-9a-f]{8}")
SESSION_ID = re.compile(r"[0-9A-Za-z][0-9A-Za-z_-]{0,199}")
# Candidates from the live registries outrank hook records, which can be stale.
REGISTRY_RANK = 1 << 62
# The dashboard's own settings and the launching CLI's markers must not leak into the terminals.
HIDDEN_ENV = {"PYTHONPATH", "PYTHONDONTWRITEBYTECODE", "CLAUDECODE", "CODEX_THREAD_ID"}
HIDDEN_ENV_PREFIXES = ("CLAUDE_CODE_",)
NO_SERVER = ("no server running", "error connecting to")
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# tmux sets these itself, or they describe the launcher's shell rather than the terminal.
KEEP_ENV = {"PWD", "OLDPWD", "TERM", "TMUX", "TMUX_PANE", "SHLVL", "_"}


def clean_env():
    return {
        key: value for key, value in os.environ.items()
        if key not in HIDDEN_ENV and not key.startswith(HIDDEN_ENV_PREFIXES)
    }


def tmux(*args, cwd=None):
    try:
        return subprocess.run(
            ["tmux", "-u", "-L", SERVER, "-f", str(CONFIG), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=10, cwd=cwd, env=clean_env(),
        )
    except FileNotFoundError:
        raise RuntimeError("tmux が見つかりません。") from None


def sync_environment():
    """Make the next session start from this process's clean environment, not from the one the tmux server began with.

    A new session copies the server's global environment, and only the variables named in `update-environment`
    are then refreshed from the client that starts it. Naming every variable, including the ones the server
    still carries from an earlier launch, makes stale values vanish and current ones apply.
    """
    names = {name for name in clean_env() if ENV_NAME.fullmatch(name)}
    shown = tmux("show-environment", "-g")
    if shown.returncode == 0:
        for line in shown.stdout.splitlines():
            name = line.lstrip("-").split("=", 1)[0]
            if ENV_NAME.fullmatch(name):
                names.add(name)
    names -= KEEP_ENV
    # A server that has not started yet reads tmux.conf, and its first session is the one that starts it.
    tmux("set-option", "-g", "update-environment", " ".join(sorted(names)),
         ";", "set-option", "-g", "remain-on-exit", "failed")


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


def session_memory(candidates, table):
    """Resident memory in KiB of each session's CLI process and its descendants, as [provider, id, kib] entries."""
    memory = {}
    for provider, session_id, pid, _ in candidates:
        tree = process_tree(pid, table)
        used = sum(table[member][1] for member in tree if member in table)
        key = (provider, session_id)
        memory[key] = max(memory.get(key, 0), used)
    return [[provider, session_id, used] for (provider, session_id), used in memory.items()]


def terminals(candidates=(), table=None):
    """List the dashboard's terminals with their memory use and, when known, the session they run.

    No tmux server, or no tmux at all, means no terminals. Any other failure raises, so that a caller
    can tell it apart from an empty list.
    """
    if shutil.which("tmux") is None:
        return []
    # A path can hold tabs and newlines, so the format leaves it out and it is read from /proc instead.
    result = tmux("list-panes", "-a", "-F",
                  "#{session_name}\t#{pane_pid}\t#{session_created}\t#{pane_dead}\t#{pane_dead_status}\t#{@resume}")
    if result.returncode != 0:
        if any(message in result.stderr for message in NO_SERVER):
            return []
        raise RuntimeError(result.stderr.strip() or "tmux の一覧を取得できません。")
    listed, seen = [], set()
    for line in result.stdout.splitlines():
        try:
            name, pid, created, dead, status, resume = line.split("\t")
            provider = provider_of(name)
            pid, created = int(pid), int(created)
        except ValueError:
            continue
        if name in seen:
            continue
        seen.add(name)
        table = table or process_table()
        # A pane whose command failed stays on screen with its output, until the user ends it.
        exited = dead == "1"
        tree = set() if exited else process_tree(pid, table)
        session_id = match_session(provider, tree, candidates)
        try:
            cwd = os.readlink(f"/proc/{pid}/cwd") if not exited else ""
        except OSError:
            cwd = ""
        listed.append({
            "name": name, "provider": provider, "cwd": cwd, "created": created * 1000,
            "memoryKb": sum(table[member][1] for member in tree if member in table),
            "session": [provider, session_id] if session_id else None,
            "resume": resume or None,
            "exited": int(status) if exited and status.lstrip("-").isdigit() else (0 if exited else None),
        })
    return sorted(listed, key=lambda item: item["created"])


def start(provider, cwd, resume=None):
    if provider not in PROVIDERS:
        raise ValueError("製品の指定が不正です。")
    if not isinstance(cwd, str) or not cwd.startswith("/") or not Path(cwd).is_dir():
        raise ValueError("ディレクトリが見つかりません。")
    command = [provider]
    if provider == "codex":
        # Give the pane its own App Server so external resumes encounter Codex's writer lock.
        command.append("--no-daemon")
    if resume is not None:
        if not isinstance(resume, str) or not SESSION_ID.fullmatch(resume):
            raise ValueError("セッションの指定が不正です。")
        command += ["--resume", resume] if provider == "claude" else ["resume", resume]
    if shutil.which(provider) is None:
        raise RuntimeError(f"{provider} コマンドが見つかりません。")
    name = f"sd-{provider}-{secrets.token_hex(4)}"
    sync_environment()
    # `-c` would expand tmux formats such as `#(command)` in the path, so the directory is the client's own.
    result = tmux("new-session", "-d", "-s", name, "-x", "200", "-y", "50", "--", *command, cwd=cwd)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "tmux を起動できません。")
    if resume is not None:
        # The dashboard refuses to resume this session again while the terminal lives. If the command already
        # failed and the session is gone, there is nothing left to guard.
        tmux("set-option", "-t", f"={name}:", "@resume", resume)
    return name


def exists(name):
    provider_of(name)
    return tmux("has-session", "-t", f"={name}").returncode == 0


def kill(name):
    provider_of(name)
    result = tmux("kill-session", "-t", f"={name}")
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "端末が見つかりません。")


