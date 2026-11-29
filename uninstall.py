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

from install import CLAUDE, COMPACT_ENV, NAME, SETTINGS, remove_our_hooks, strip_block


def main(argv):
    if SETTINGS.exists():
        s = json.loads(SETTINGS.read_text("utf-8"))
        remove_our_hooks(s)
        if "env" in s:
            s["env"].pop(COMPACT_ENV, None)
            if not s["env"]:
                del s["env"]
        SETTINGS.write_text(json.dumps(s, indent=2), "utf-8")
        print(" ✓ trimmer and handoff hooks removed, auto-compact back to Claude's default")
    if shutil.which("claude"):
        for name in (NAME, "cheap-context"):
            subprocess.run([shutil.which("claude"), "mcp", "remove", "--scope", "user", name], capture_output=True)
        print(" ✓ MCP server removed")
    shutil.rmtree(CLAUDE / "skills" / "handoff", ignore_errors=True)
    print(" ✓ /handoff skill removed")
    md = CLAUDE / "CLAUDE.md"
    if md.exists():
        md.write_text(strip_block(md.read_text("utf-8")), "utf-8")
        print(" ✓ token-saving block removed from ~/.claude/CLAUDE.md")
    if "--index" in argv:
        import os
        shutil.rmtree(Path(os.environ.get("LUXURY_CONTEXT_HOME") or Path.home() / ".luxury-context"), ignore_errors=True)
        print(" ✓ search indexes and logs deleted")
    print("Done. Start a new Claude Code session for it to take effect.")


if __name__ == "__main__":
    main(sys.argv[1:])
