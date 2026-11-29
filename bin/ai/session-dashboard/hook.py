#!/usr/bin/env python3
"""Keep the existing Claude Code and Codex hook commands working."""
import os
from pathlib import Path
import sys

hook = Path(__file__).resolve().parents[3] / "apps" / "session-dashboard" / "hook.py"
os.execv(sys.executable, [sys.executable, str(hook), *sys.argv[1:]])
