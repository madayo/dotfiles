#!/usr/bin/env bash
set -euo pipefail

app_dir="$(cd "$(dirname "$0")" && pwd)"
apps_dir="$(dirname "$app_dir")"
repo_dir="$(dirname "$apps_dir")"
export SESSION_DASHBOARD_STATE_DIR="${SESSION_DASHBOARD_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/session-dashboard}"
export CLAUDE_PROJECTS_DIR="${CLAUDE_PROJECTS_DIR:-${CLAUDE_CONFIG_DIR:-$HOME/.claude}/projects}"
export SESSION_DASHBOARD_PORT="${SESSION_DASHBOARD_PORT:-42673}"
export DASHBOARD_UID="$(id -u)"
export DASHBOARD_GID="$(id -g)"
export PYTHONDONTWRITEBYTECODE=1
compose=(docker compose -f "$apps_dir/compose.yaml")

bridge_ready() {
  python3 -c '
from importlib import import_module
from host import source_version
history = import_module("session-dashboard.history")
try:
    if history.bridge("local/version") != source_version():
        raise SystemExit(1)
except (OSError, ValueError, RuntimeError):
    raise SystemExit(1)
'
}

stop_bridge() {
  local pid attempt
  [ -s "$SESSION_DASHBOARD_STATE_DIR/bridge.pid" ] || return 0
  read -r pid < "$SESSION_DASHBOARD_STATE_DIR/bridge.pid"
  if [[ "$pid" =~ ^[0-9]+$ ]] && [ -r "/proc/$pid/cmdline" ] &&
      tr '\0' '\n' < "/proc/$pid/cmdline" | grep -Fxq -e "$app_dir/host.py" -e "$repo_dir/bin/ai/session-dashboard/host.py"; then
    kill "$pid" 2>/dev/null || true
    for attempt in {1..50}; do
      [[ -s "$SESSION_DASHBOARD_STATE_DIR/bridge.pid" ]] || break
      sleep 0.1
    done
  fi
}

case "${1:-up}" in
  up)
    command -v codex >/dev/null
    command -v python3 >/dev/null
    [ -d "$CLAUDE_PROJECTS_DIR" ] || {
      echo "Claude Code の履歴ディレクトリが見つかりません: $CLAUDE_PROJECTS_DIR" >&2
      exit 1
    }
    install -d -m 700 "$SESSION_DASHBOARD_STATE_DIR"
    command -v tmux >/dev/null || echo "tmux が見つかりません。ブラウザ内の端末は使えません。" >&2
    # The terminal API can run commands on the host, so the browser needs this token (see app.py).
    token_file="$SESSION_DASHBOARD_STATE_DIR/terminal-token"
    [ -s "$token_file" ] || (umask 077 && python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > "$token_file")
    export PYTHONPATH="$app_dir:$apps_dir${PYTHONPATH:+:$PYTHONPATH}"
    started_bridge=0
    if ! bridge_ready; then
      stop_bridge
      python3 "$app_dir/host.py" --launch > "$SESSION_DASHBOARD_STATE_DIR/bridge.log" 2>&1 </dev/null
      started_bridge=1
      for attempt in {1..30}; do
        bridge_ready && break
        sleep 0.1
      done
      if ! bridge_ready; then
        echo "Codex の履歴に接続できません。$SESSION_DASHBOARD_STATE_DIR/bridge.log を確認してください。" >&2
        stop_bridge
        exit 1
      fi
    fi
    if ! "${compose[@]}" up --build -d --wait; then
      if [[ "$started_bridge" == 1 ]]; then stop_bridge; fi
      exit 1
    fi
    printf 'http://127.0.0.1:%s/\n' "$SESSION_DASHBOARD_PORT"
    printf 'ブラウザの端末を使うには、次の URL を一度開く（トークン付き。他人に見せない）:\nhttp://127.0.0.1:%s/session-dashboard/api/login?token=%s\n' \
      "$SESSION_DASHBOARD_PORT" "$(cat "$token_file")"
    ;;
  down)
    "${compose[@]}" down
    stop_bridge
    ;;
  logs)
    "${compose[@]}" logs -f dashboard
    ;;
  tui|tui-setup)
    # The terminal UI's library lives in its own virtual environment, apart from the container's.
    venv="${XDG_DATA_HOME:-$HOME/.local/share}/session-dashboard/venv"
    if [[ "$1" == tui-setup ]]; then
      python3 -m venv "$venv"
      "$venv/bin/pip" install -r "$app_dir/requirements-tui.txt"
      exit 0
    fi
    if ! "$venv/bin/python" -c 'import textual' 2>/dev/null; then
      echo "先に session-dashboard.sh tui-setup を実行してください。" >&2
      exit 1
    fi
    # It reads the running dashboard, so `up` comes first.
    exec "$venv/bin/python" "$app_dir/tui.py"
    ;;
  *)
    echo "Usage: bin/ai/session-dashboard.sh [up|down|logs|tui|tui-setup]" >&2
    exit 2
    ;;
esac
