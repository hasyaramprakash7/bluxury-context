"""Removes everything install.py added. Project CLAUDE.md files and HANDOFF.md files are left alone (they are yours).

  py -3.11 uninstall.py            remove hook, MCP server, /handoff skill and the CLAUDE.md block
  py -3.11 uninstall.py --index    also delete the search indexes and trimmed-output logs
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows consoles default to cp1252
from pathlib import Path

from install import CLAUDE, SETTINGS, strip_block


def main(argv):
    if SETTINGS.exists():
        s = json.loads(SETTINGS.read_text("utf-8"))
        post = s.get("hooks", {}).get("PostToolUse", [])
        s.setdefault("hooks", {})["PostToolUse"] = [g for g in post if "trim_hook.py" not in json.dumps(g)]
        if not s["hooks"]["PostToolUse"]:
            del s["hooks"]["PostToolUse"]
        if not s["hooks"]:
            del s["hooks"]
        SETTINGS.write_text(json.dumps(s, indent=2), "utf-8")
        print(" ✓ trimmer hook removed")
    if shutil.which("claude"):
        subprocess.run([shutil.which("claude"), "mcp", "remove", "--scope", "user", "cheap-context"], capture_output=True)
        print(" ✓ search_code MCP server removed")
    shutil.rmtree(CLAUDE / "skills" / "handoff", ignore_errors=True)
    print(" ✓ /handoff skill removed")
    md = CLAUDE / "CLAUDE.md"
    if md.exists():
        md.write_text(strip_block(md.read_text("utf-8")), "utf-8")
        print(" ✓ token-saving block removed from ~/.claude/CLAUDE.md")
    if "--index" in argv:
        import os
        shutil.rmtree(Path(os.environ.get("LOCALAPPDATA", Path.home())) / "cheap-context", ignore_errors=True)
        print(" ✓ search indexes and logs deleted")
    print("Done. Start a new Claude Code session for it to take effect.")


if __name__ == "__main__":
    main(sys.argv[1:])
