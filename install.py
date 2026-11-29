"""Installs cheap-context into Claude Code (user level, all projects). Safe to run again.

  py -3.11 install.py                      install everything
  py -3.11 install.py --project <folder>   also add a starter CLAUDE.md to that project (if it has none)
  py -3.11 install.py --index <folder>     also pre-build the search index for that project

What it changes (uninstall.py undoes all of it):
  ~/.claude/settings.json      + PostToolUse hook (output trimmer)    — backed up first to ~/.claude/backups/
  ~/.claude.json (via CLI)     + MCP server "cheap-context" (search_code)
  ~/.claude/skills/handoff/    + the /handoff skill
  ~/.claude/CLAUDE.md          + a short "saving tokens" block between markers
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows consoles default to cp1252
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
CLAUDE = Path.home() / ".claude"
SETTINGS = CLAUDE / "settings.json"
PY = Path(sys.executable).as_posix()
# the search server runs in the project's own venv when present (it has tree-sitter); hooks need only the stdlib
_venv = HERE / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
SERVER_PY = _venv.as_posix() if _venv.exists() else PY
MARK_START, MARK_END = "<!-- cheap-context:start -->", "<!-- cheap-context:end -->"


def step(msg):
    print(" ✓", msg)


def install_hook():
    CLAUDE.mkdir(exist_ok=True)
    settings = json.loads(SETTINGS.read_text("utf-8")) if SETTINGS.exists() else {}
    if SETTINGS.exists():
        (CLAUDE / "backups").mkdir(exist_ok=True)
        bak = CLAUDE / "backups" / f"settings.json.before-cheap-context-{time.strftime('%Y%m%d-%H%M%S')}"
        shutil.copy2(SETTINGS, bak)
        step(f"backed up settings to {bak}")
    post = settings.setdefault("hooks", {}).setdefault("PostToolUse", [])
    post[:] = [g for g in post if "trim_hook.py" not in json.dumps(g)]  # no duplicates on re-run
    post.append({"matcher": "Bash|PowerShell",
                 "hooks": [{"type": "command", "command": f'"{PY}" "{(HERE / "trim_hook.py").as_posix()}"', "timeout": 20}]})
    SETTINGS.write_text(json.dumps(settings, indent=2), "utf-8")
    step("output trimmer hook added (Bash and PowerShell output over 6,000 characters)")


def install_mcp():
    claude = shutil.which("claude")
    if not claude:
        print(" ! 'claude' command not found: add the MCP server by hand:\n"
              f'   claude mcp add --scope user cheap-context -- "{SERVER_PY}" "{(HERE / "server.py").as_posix()}"')
        return
    subprocess.run([claude, "mcp", "remove", "--scope", "user", "cheap-context"], capture_output=True)
    r = subprocess.run([claude, "mcp", "add", "--scope", "user", "cheap-context", "--", SERVER_PY, str(HERE / "server.py")],
                       capture_output=True, text=True)
    if r.returncode:
        print(" ! MCP add failed:", (r.stderr or r.stdout).strip())
    else:
        step("search_code tool registered (MCP server 'cheap-context', user scope)")


def install_skill():
    dst = CLAUDE / "skills" / "handoff"
    dst.mkdir(parents=True, exist_ok=True)
    shutil.copy2(HERE / "files" / "handoff_SKILL.md", dst / "SKILL.md")
    step("/handoff skill installed")


def install_memory_block():
    path = CLAUDE / "CLAUDE.md"
    text = path.read_text("utf-8") if path.exists() else ""
    text = strip_block(text)
    block = (HERE / "files" / "user_CLAUDE_block.md").read_text("utf-8").strip()
    path.write_text((text.rstrip() + "\n\n" if text.strip() else "") + block + "\n", "utf-8")
    step("token-saving rules added to ~/.claude/CLAUDE.md")


def strip_block(text: str) -> str:
    if MARK_START in text and MARK_END in text:
        a, b = text.index(MARK_START), text.index(MARK_END) + len(MARK_END)
        text = text[:a].rstrip() + "\n" + text[b:].lstrip()
    return text


def project_memory(folder: str):
    root = Path(folder)
    target = root / "CLAUDE.md"
    if target.exists():
        print(f" - {target} already exists, left unchanged")
        return
    target.write_text(f"# {root.name} — quick memory\n\n"
                      "Keep this short (it is read every session). Point to docs instead of copying them.\n\n"
                      "## What it is\n- \n\n## How to run / test\n- \n\n## Rules\n- \n"
                      "- If `HANDOFF.md` exists here, read it first.\n", "utf-8")
    step(f"project memory written: {target}")


def main(argv):
    print("Installing cheap-context …")
    install_hook()
    install_mcp()
    install_skill()
    install_memory_block()
    for flag, fn in (("--project", project_memory), ("--index", None)):
        if flag in argv and argv.index(flag) + 1 < len(argv):
            folder = argv[argv.index(flag) + 1]
            if fn:
                fn(folder)
            else:
                print(" … building search index (first time can take a few minutes)")
                subprocess.run([SERVER_PY, str(HERE / "server.py"), "--index", folder])
    print("Done. Start a NEW Claude Code session so it loads the hook, the tool and the skill.")


if __name__ == "__main__":
    main(sys.argv[1:])
