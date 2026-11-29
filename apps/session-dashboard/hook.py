#!/usr/bin/env python3
"""Record metadata only. Claude and Codex keep the actual conversations."""
import json
import sqlite3
import sys

from events import enqueue, flush_events

EVENTS = {"SessionStart", "SessionEnd", "Interrupt", "UserPromptSubmit", "Stop",
          "PermissionRequest", "PermissionDenied", "PreToolUse", "PostToolUse",
          "PostToolUseFailure"}
CLAUDE_EVENTS = {"stop": "Stop", "prompt": "UserPromptSubmit", "permission": "PermissionRequest",
                 "session_end": "SessionEnd"}

if __name__ == "__main__":
    try:
        provider = sys.argv[1]
        payload = json.load(sys.stdin)
        event = payload.get("hook_event_name") or CLAUDE_EVENTS.get(sys.argv[2] if len(sys.argv) > 2 else "")
        if event in EVENTS and (
            event != "PreToolUse" or payload.get("tool_name") in {"AskUserQuestion", "request_user_input"}
        ):
            if enqueue(provider, payload, event):
                flush_events()
    except (OSError, ValueError, sqlite3.Error, AttributeError, TypeError) as error:
        print(f"Session dashboard: {type(error).__name__}", file=sys.stderr)
