"""Terminal UI: the session list on the left and the selected CLI on the right, inside tmux.

This file arranges the panes and handles the terminals; the list itself is tui_app.py. The sessions live in the
same private tmux server as the browser's terminals; a second tmux server only arranges the two panes.
"""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import termios
import time

from state import start_time
import terminal
import tui_client

SCRIPT = Path(__file__).resolve()
APP = SCRIPT.with_name("tui_app.py")
SERVER = "session-dashboard-tui"
CONFIG = SCRIPT.with_name("tui-tmux.conf")
LIST_WIDTH = 60


def open_plan(row, listed):
    """Decide what opening a row does: ("attach", name), ("resume", None) or ("refuse", reason)."""
    if row.get("terminal"):
        return "attach", row["terminal"]
    if row.get("active") or row.get("nativeActive"):
        return "refuse", "別の端末（CUI）で開いているセッションです。"
    for item in listed:
        if item.get("resume") == row["id"] and item["provider"] == row["provider"]:
            return "attach", item["name"]
    if not row.get("historyAvailable"):
        return "refuse", "会話履歴がないため、再開できません。"
    return "resume", None


def claude_processes(config):
    """Map each Claude Code session to the live interactive processes that have it open.

    Claude Code records every process under `sessions/` and lets two of them resume the same session.
    """
    found = {}
    for entry in (config / "sessions").glob("*.json"):
        try:
            record = json.loads(entry.read_text())
            pid = int(record["pid"])
            started = start_time(pid)
            # procStart rejects a record left behind by a process whose PID was reused.
            if (record.get("kind", "interactive") == "interactive" and started
                    and record.get("procStart") in (None, started)
                    and Path(f"/proc/{pid}/comm").read_text().strip() == "claude"):
                found.setdefault(record["sessionId"], []).append(pid)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return found


def duplicate_sessions():
    """{session id: [(pid, dashboard terminal or None, tty)]} for the sessions that run more than once."""
    config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    repeated = {key: pids for key, pids in claude_processes(config).items() if len(pids) > 1}
    if not repeated:
        return {}
    listed = terminal.tmux("list-panes", "-a", "-F", "#{session_name}\t#{pane_pid}")
    table = terminal.process_table()
    owner = {}
    for line in listed.stdout.splitlines() if listed.returncode == 0 else []:
        name, _, pid = line.partition("\t")
        if pid.isdigit():
            owner.update(dict.fromkeys(terminal.process_tree(int(pid), table), name))

    def tty(pid):
        try:
            return os.readlink(f"/proc/{pid}/fd/0")
        except OSError:
            return "不明"

    return {key: [(pid, owner.get(pid), tty(pid)) for pid in sorted(pids)] for key, pids in repeated.items()}


def outer(*args):
    return subprocess.run(["tmux", "-u", "-L", SERVER, "-f", str(CONFIG), *args], capture_output=True, text=True)


def command(script, *args):
    return shlex.join([sys.executable, str(script), *args])


class Host:
    """What the list asks of this machine: the terminals, and the two panes."""

    def __init__(self, list_pane, session_pane):
        self.list_pane = list_pane
        self.session_pane = session_pane

    def terminals(self):
        return terminal.terminals()

    def duplicates(self):
        return duplicate_sessions()

    def start(self, provider, cwd, resume=None):
        return terminal.start(provider, cwd, resume)

    def pick_folder(self):
        """Run fzf in the list's terminal and return a directory, or None on cancel."""
        fzf = shutil.which("fzf")
        if fzf is None:
            raise RuntimeError("fzf が見つかりません。")
        home = Path.home()
        # Own the output format so shell fzf options cannot add fields or multiple selections.
        env = {**os.environ, "FZF_DEFAULT_OPTS": "", "FZF_DEFAULT_OPTS_FILE": ""}
        with subprocess.Popen(["find", ".", "-name", ".*", "!", "-name", ".", "-prune",
                               "-o", "-type", "d", "-print0"],
                              cwd=home, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as folders:
            try:
                selected = subprocess.run([fzf, "--scheme=path", "--read0", "--print0"],
                                          stdin=folders.stdout, stdout=subprocess.PIPE, env=env)
            finally:
                folders.stdout.close()
                if folders.poll() is None:
                    folders.terminate()
        if selected.returncode in (1, 130):
            return None
        if selected.returncode != 0:
            raise RuntimeError(f"fzf を実行できませんでした（終了コード {selected.returncode}）。")
        path = os.fsdecode(selected.stdout.removesuffix(b"\0"))
        return os.path.abspath(home / path)

    def kill(self, name):
        terminal.kill(name)

    def exists(self, name):
        return terminal.exists(name)

    def show(self, name):
        """Put a session in the right pane and move the keyboard there."""
        outer("respawn-pane", "-k", "-t", self.session_pane, command(SCRIPT, "view", name))
        outer("select-pane", "-t", self.session_pane)

    def detach(self):
        """Clear the right pane; the session keeps running."""
        outer("respawn-pane", "-k", "-t", self.session_pane, command(SCRIPT, "view", ""))

    def zoom(self, wanted):
        """Give the list the whole window, or give the space back. Return whether a pane was zoomed before."""
        zoomed = outer("display-message", "-p", "-t", self.list_pane, "#{window_zoomed_flag}").stdout.strip() == "1"
        if zoomed != wanted:
            outer("resize-pane", "-Z", "-t", self.list_pane)
        return zoomed

    def quit(self):
        outer("kill-server")


def view(name):
    """Run in the right pane: attach to the session until it ends, then wait for the next choice."""
    if name:
        terminal.provider_of(name)
        env = {key: value for key, value in os.environ.items() if key != "TMUX"}
        subprocess.run(["tmux", "-u", "-L", terminal.SERVER, "-f", str(terminal.CONFIG),
                        "attach-session", "-t", f"={name}"], env=env)
    print("\033[2J\033[H左の一覧でセッションを選んでください。\n\n"
          "  F12   一覧と端末の切り替え（マウスのクリックでも可）\n"
          "  F10   いまの側を最大化・元に戻す\n\n"
          "一覧側で ? を押すと、キーの一覧を表示します。", flush=True)
    while True:
        time.sleep(3600)


def attach(command, env, tty=0):
    """Run the tmux client, then put the tty settings back however it ended. Return its exit code.

    The tmux server puts them back when the client leaves. If the server goes away first, they stay raw and the
    shell is left without echo, so they are also saved here, which does not depend on how the client ended.
    """
    try:
        saved = termios.tcgetattr(tty)
    except termios.error:
        saved = None
    try:
        return subprocess.run(command, env=env, stdin=tty).returncode
    finally:
        if saved is not None:
            try:
                # TCSAFLUSH also drops input that arrived after the client left, such as mouse reports.
                termios.tcsetattr(tty, termios.TCSAFLUSH, saved)
            except termios.error:
                pass


def launch():
    if shutil.which("tmux") is None:
        raise RuntimeError("tmux が見つかりません。")
    try:
        tui_client.Client(timeout=15).sessions()
    except tui_client.ApiError as error:
        raise RuntimeError("ダッシュボードに接続できません。先に session-dashboard.sh up を実行してください。\n"
                           f"{error}") from None
    env = {key: value for key, value in os.environ.items() if key != "TMUX"}
    if outer("has-session", "-t", "=main").returncode != 0:
        size = shutil.get_terminal_size()
        created = outer("new-session", "-d", "-s", "main", "-x", str(size.columns), "-y", str(size.lines),
                        "-P", "-F", "#{pane_id}", command(SCRIPT, "view", ""))
        if created.returncode != 0:
            raise RuntimeError(created.stderr.strip() or "tmux を起動できません。")
        pane = created.stdout.strip()
        split = outer("split-window", "-h", "-b", "-l", str(LIST_WIDTH), "-t", pane, command(APP, pane))
        if split.returncode != 0:
            outer("kill-server")
            raise RuntimeError(split.stderr.strip() or "画面を分割できません。")
    return attach(["tmux", "-u", "-L", SERVER, "-f", str(CONFIG), "attach-session", "-t", "=main"], env)


def main(args):
    try:
        if not args:
            return launch()
        elif args[0] == "view":
            view(args[1])
        else:
            raise ValueError("Usage: tui.py")
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
