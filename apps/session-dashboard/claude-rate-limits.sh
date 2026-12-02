#!/usr/bin/env bash
set -u

# Update each reported window atomically and keep the last reading for windows absent from the input.
save_rate_limit() (
  umask 077
  state_dir=${SESSION_DASHBOARD_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/session-dashboard}
  mkdir -p -- "$state_dir" || exit
  snapshot=$(mktemp "$state_dir/.claude-rate-limits.XXXXXX") || exit
  trap 'rm -f -- "$snapshot"' EXIT
  jq -cen --arg used "$2" --arg reset "$3" '{
    usedPercent: ($used | tonumber? // null),
    resetsAt: ($reset | tonumber? // null),
    observedAt: (now | floor)
  }' > "$snapshot" && mv -f -- "$snapshot" "$state_dir/claude-rate-limit-$1.json"
)

if [[ -n "$1" || -n "$2" ]]; then
  save_rate_limit 5h "$1" "$2" || true
fi
if [[ -n "$3" || -n "$4" ]]; then
  save_rate_limit 1w "$3" "$4" || true
fi
