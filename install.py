"""Installs bluxury-context into Claude Code (user level, all projects). Safe to run again.

  py -3.11 install.py                      install everything
  py -3.11 install.py --compact-at 75      auto-compact when the context is 75% full (default 80; 0 = Claude's default)
  py -3.11 install.py --project <folder>   also add a starter CLAUDE.md to that project (if it has none)
  py -3.11 install.py --index <folder>     also pre-build the code index for that project

What it changes (uninstall.py undoes all of it):
  ~/.claude/settings.json      + hooks: output trimmer (PostToolUse), read guide (PreToolUse), handoff (PreCompact, PostCompact,
                                 SessionStart, SessionEnd); env CLAUDE_AUTOCOMPACT_PCT_OVERRIDE — backed up first
  ~/.claude.json (via CLI)     + MCP server "bluxury-context" (repo_map, outline, find_symbol, find_references, search_code)
  ~/.claude/skills/handoff/    + the /handoff skill (a hand-written handoff, when you want one)
  ~/.claude/CLAUDE.md          + a short "saving tokens" block between markers
An older "cheap-context" install is removed on the way.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows consoles default to cp1252

HERE = Path(__file__).resolve().parent
CLAUDE = Path.home() / ".claude"
SETTINGS = CLAUDE / "settings.json"
PY = Path(sys.executable).as_posix()
# the MCP server runs in the project's own venv when present (it has tree-sitter); the hooks use it for outlines
_venv = HERE / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
SERVER_PY = _venv.as_posix() if _venv.exists() else PY
NAME = "bluxury-context"
MARKS = [("<!-- bluxury-context:start -->", "<!-- bluxury-context:end -->"),
         ("<!-- luxury-context:start -->", "<!-- luxury-context:end -->"),  # older names
         ("<!-- cheap-context:start -->", "<!-- cheap-context:end -->")]
OURS = ("trim_hook.py", "handoff_hook.py", "guide_hook.py", "browser_hook.py")
HANDOFF_EVENTS = {"PreCompact": "", "PostCompact": "", "SessionStart": "", "SessionEnd": ""}
COMPACT_ENV = "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE"


def step(msg):
    print(" ✓", msg)


def remove_our_hooks(settings: dict) -> None:
    hooks = settings.get("hooks", {})
    for event in list(hooks):
        hooks[event] = [g for g in hooks[event] if not any(n in json.dumps(g) for n in OURS)]
        if not hooks[event]:
            del hooks[event]
    if "hooks" in settings and not settings["hooks"]:
        del settings["hooks"]


def cmd(script: str) -> str:
    return f'"{SERVER_PY}" "{(HERE / script).as_posix()}"'


def install_settings(compact_at: int):
    CLAUDE.mkdir(exist_ok=True)
    settings = json.loads(SETTINGS.read_text("utf-8")) if SETTINGS.exists() else {}
    if SETTINGS.exists():
        (CLAUDE / "backups").mkdir(exist_ok=True)
        bak = CLAUDE / "backups" / f"settings.json.before-{NAME}-{time.strftime('%Y%m%d-%H%M%S')}"
        shutil.copy2(SETTINGS, bak)
        step(f"backed up settings to {bak}")
    remove_our_hooks(settings)  # no duplicates on re-run, and drops an old cheap-context path
    hooks = settings.setdefault("hooks", {})
    hooks.setdefault("PostToolUse", []).append(
        {"matcher": "Bash|PowerShell|Grep", "hooks": [{"type": "command", "command": cmd("trim_hook.py"), "timeout": 20}]})
    step("output trimmer hook added (long command output and big code dumps)")
    hooks.setdefault("PreToolUse", []).append(
        {"matcher": "Read", "hooks": [{"type": "command", "command": cmd("guide_hook.py"), "timeout": 20}]})
    step("read guide hook added (outline first for big code files)")
    browser = cmd("browser_hook.py")
    hooks["PreToolUse"].append({"matcher": "mcp__.*(claude-in-chrome|Claude_Browser)__(computer|browser_batch)$",
                                "hooks": [{"type": "command", "command": browser, "timeout": 20}]})
    hooks["PostToolUse"].append({"matcher": "mcp__.*(claude-in-chrome|Claude_Browser)__.*",
                                 "hooks": [{"type": "command", "command": browser, "timeout": 20}]})
    step("browser saver hooks added (smaller screenshots, shorter page dumps)")
    for event, matcher in HANDOFF_EVENTS.items():
        hooks.setdefault(event, []).append(
            {"matcher": matcher, "hooks": [{"type": "command", "command": cmd("handoff_hook.py"), "timeout": 30}]})
    step("automatic handoff hooks added (saved before every compact and at the end of every chat)")
    env = settings.setdefault("env", {})
    if compact_at > 0:
        env[COMPACT_ENV] = str(compact_at)
        step(f"auto-compact at {compact_at}% of the context window")
    else:
        env.pop(COMPACT_ENV, None)
    if not env:
        del settings["env"]
    SETTINGS.write_text(json.dumps(settings, indent=2), "utf-8")


def install_mcp():
    claude = shutil.which("claude")
    if not claude:
        print(" ! 'claude' command not found: add the MCP server by hand:\n"
              f'   claude mcp add --scope user {NAME} -- "{SERVER_PY}" "{(HERE / "server.py").as_posix()}"')
        return
    for old in (NAME, "luxury-context", "cheap-context"):
        subprocess.run([claude, "mcp", "remove", "--scope", "user", old], capture_output=True)
    r = subprocess.run([claude, "mcp", "add", "--scope", "user", NAME, "--", SERVER_PY, str(HERE / "server.py")],
                       capture_output=True, text=True)
    if r.returncode:
        print(" ! MCP add failed:", (r.stderr or r.stdout).strip())
    else:
        step(f"code tools registered (MCP server '{NAME}', user scope, {'venv' if SERVER_PY != PY else 'system'} Python)")


def install_skill():
    dst = CLAUDE / "skills" / "handoff"
    dst.mkdir(parents=True, exist_ok=True)
    shutil.copy2(HERE / "files" / "handoff_SKILL.md", dst / "SKILL.md")
    step("/handoff skill installed")


def install_memory_block():
    path = CLAUDE / "CLAUDE.md"
    text = strip_block(path.read_text("utf-8") if path.exists() else "")
    block = (HERE / "files" / "user_CLAUDE_block.md").read_text("utf-8").strip()
    path.write_text((text.rstrip() + "\n\n" if text.strip() else "") + block + "\n", "utf-8")
    step("token-saving rules added to ~/.claude/CLAUDE.md")


def strip_block(text: str) -> str:
    for start, end in MARKS:
        if start in text and end in text:
            a, b = text.index(start), text.index(end) + len(end)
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


def arg(argv, flag):
    return argv[argv.index(flag) + 1] if flag in argv and argv.index(flag) + 1 < len(argv) else None


def migrate_data():
    """Older versions kept indexes in %LOCALAPPDATA%; the desktop app redirects that folder, so use ~/.bluxury-context."""
    import os
    import home
    new = home.store()
    local = os.environ.get("LOCALAPPDATA")
    for old in ([Path(local) / NAME, Path(local) / "cheap-context"] if local else []):
        if old.is_dir() and not new.exists():
            shutil.move(str(old), str(new))
            step(f"moved existing indexes from {old} to {new}")
        elif old.is_dir():
            shutil.rmtree(old, ignore_errors=True)
            step(f"removed old data folder {old}")


def main(argv):
    print(f"Installing {NAME} …")
    migrate_data()
    install_settings(int(arg(argv, "--compact-at") or 80))
    install_mcp()
    install_skill()
    install_memory_block()
    if arg(argv, "--project"):
        project_memory(arg(argv, "--project"))
    if arg(argv, "--index"):
        print(" … building the code index (first time can take a few minutes)")
        subprocess.run([SERVER_PY, str(HERE / "server.py"), "--index", arg(argv, "--index")])
    print("Done. Start a NEW Claude Code session so it loads the hooks, the tools and the skill.")


if __name__ == "__main__":
    main(sys.argv[1:])
