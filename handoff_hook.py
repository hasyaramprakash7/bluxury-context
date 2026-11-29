"""Automatic handoff for Claude Code: no /handoff needed.

One script, four hook events (installed by install.py):
  PreCompact     before any compact (auto or /compact): pull the hard facts out of the chat record — goal, the
                 user's latest requests, files changed, commits, open errors, the task list — into a handoff file.
  PostCompact    save Claude's own compact summary next to those facts.
  SessionStart   after a compact: give Claude the facts (the summary is already there).
                 new chat / after /clear in the same folder: give Claude the latest handoff, so it can continue.
  SessionEnd     closing a chat also saves a handoff.

Facts are read from the transcript file, not written by a model, so they cost nothing and can't be misremembered.
Handoffs live in ~/.luxury-context/handoffs/<folder hash>/ (latest.md + dated history, newest 30 kept).
LUXURY_CONTEXT_HANDOFF=0 turns it off; LUXURY_CONTEXT_HANDOFF_DAYS (default 3) is how old a handoff may be and
still be offered to a new chat.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

STORE = Path(os.environ.get("LUXURY_CONTEXT_HOME") or Path.home() / ".luxury-context") / "handoffs"
MAX_DAYS = float(os.environ.get("LUXURY_CONTEXT_HANDOFF_DAYS", "3"))
KEEP = 30
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
SHELL_TOOLS = {"Bash", "PowerShell"}
NOISE = re.compile(r"<(system-reminder|local-command-stdout|local-command-caveat|command-message|command-args|"
                   r"task-notification|pasted_content[^>]*)>.*?</\1[^>]*>", re.S)
COMMIT = re.compile(r"^\[[\w./-]+(?: \([\w ]+\))? ([0-9a-f]{7,})\] (.+)$", re.M)


def folder_dir(cwd: str) -> Path:
    key = hashlib.sha1(str(Path(cwd).resolve()).lower().encode()).hexdigest()[:16]
    return STORE / key


def clip(s: str, n: int) -> str:
    s = re.sub(r"\n{3,}", "\n\n", s.strip())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def user_text(content) -> str:
    if isinstance(content, str):
        text = content
    else:
        text = "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    text = NOISE.sub("", text)
    m = re.search(r"<command-name>(.*?)</command-name>", text)
    if m:
        return m.group(1).strip()  # a slash command: keep just its name
    return text.strip()


def read_records(path: str) -> tuple[list[dict], str]:
    """Records since the last compact (earlier ones are in that compact's summary, returned too)."""
    recs, summary = [], ""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if d.get("type") == "system" and d.get("subtype") == "compact_boundary":
                    recs = []
                elif d.get("isCompactSummary"):
                    summary = user_text((d.get("message") or {}).get("content") or "")
                elif d.get("type") in ("user", "assistant") and not d.get("isSidechain"):
                    recs.append(d)
    except OSError:
        pass
    return recs, summary


def facts(path: str, cwd: str) -> dict:
    asks, files, commits, errors, plan, last_ai = [], {}, [], [], None, ""
    names = {}
    recs, summary = read_records(path)
    for d in recs:
        msg = d.get("message") or {}
        content = msg.get("content")
        if d["type"] == "user":
            if d.get("isMeta") or d.get("isCompactSummary"):
                continue
            if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
                for b in content:
                    if not (isinstance(b, dict) and b.get("type") == "tool_result"):
                        continue
                    out = b.get("content")
                    out = out if isinstance(out, str) else "\n".join(
                        x.get("text", "") for x in (out or []) if isinstance(x, dict))
                    tool = names.get(b.get("tool_use_id"), "")
                    if tool in SHELL_TOOLS:
                        commits += [f"{h} {m}" for h, m in COMMIT.findall(out)]
                    if b.get("is_error"):
                        errors.append(f"{tool or 'tool'}: {clip(out, 300)}")
                continue
            t = user_text(content)
            if t and t not in ("/compact", "/clear", "compact", "clear"):
                asks.append(t)
        else:
            for b in content or []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text" and b.get("text", "").strip():
                    last_ai = b["text"]
                elif b.get("type") == "tool_use":
                    names[b.get("id")] = name = b.get("name", "")
                    inp = b.get("input") or {}
                    if name in EDIT_TOOLS and inp.get("file_path"):
                        files[inp["file_path"]] = files.get(inp["file_path"], 0) + 1
                    elif name.endswith("update_plan") and inp.get("items"):
                        plan = [(i.get("status", ""), i.get("content", "")) for i in inp["items"]]
                    elif name == "TodoWrite" and inp.get("todos"):
                        plan = [(i.get("status", ""), i.get("content", "")) for i in inp["todos"]]
    return {"cwd": cwd, "asks": asks, "files": files, "commits": commits, "errors": errors[-4:], "plan": plan,
            "last_ai": last_ai, "summary": summary}


def rel(p: str, cwd: str) -> str:
    try:
        return str(Path(p).resolve().relative_to(Path(cwd).resolve()))
    except ValueError:
        return p


def render(f: dict, summary: str = "") -> str:
    out = [f"# Handoff — {time.strftime('%Y-%m-%d %H:%M')} — {f['cwd']}"]
    summary = summary or f.get("summary", "")
    if summary:
        out += ["", "## Summary (written by Claude at the last compact)", clip(summary, 6000)]
    if f["asks"]:
        out += ["", "## What the user asked (first, then the latest)", f"- First: {clip(f['asks'][0], 500)}"]
        out += [f"- {clip(a, 400)}" for a in f["asks"][1:][-5:]]
    if f["plan"]:
        mark = {"completed": "x", "in_progress": "~"}
        out += ["", "## Task list"] + [f"- [{mark.get(s, ' ')}] {c}" for s, c in f["plan"]]
    if f["files"]:
        out += ["", "## Files changed"] + [f"- {rel(p, f['cwd'])} ({n}×)" for p, n in
                                           sorted(f["files"].items(), key=lambda x: -x[1])[:25]]
    if f["commits"]:
        out += ["", "## Commits made"] + [f"- {c}" for c in f["commits"][-10:]]
    if f["errors"]:
        out += ["", "## Last tool errors (may already be fixed)"] + [f"- {e}" for e in f["errors"]]
    if f["last_ai"]:
        out += ["", "## Claude's last message", clip(f["last_ai"], 1500)]
    return "\n".join(out) + "\n"


def save(folder: Path, text: str, event: str, session: str):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "latest.md").write_text(text, "utf-8")
    hist = folder / "history"
    hist.mkdir(exist_ok=True)
    (hist / f"{time.strftime('%Y%m%d-%H%M%S')}-{event}-{session[:8]}.md").write_text(text, "utf-8")
    for old in sorted(hist.glob("*.md"))[:-KEEP]:
        old.unlink(missing_ok=True)


def context(text: str) -> None:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}))


def main():
    if os.environ.get("LUXURY_CONTEXT_HANDOFF", "1") == "0":
        return
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8", errors="replace") or "{}")
    except ValueError:
        return
    if data.get("agent_id"):
        return  # subagents have their own short lives
    event = data.get("hook_event_name", "")
    cwd = data.get("cwd") or os.getcwd()
    session = data.get("session_id", "unknown")
    transcript = data.get("transcript_path", "")
    folder = folder_dir(cwd)
    pending = folder / f"facts-{session}.json"  # facts taken just before a compact, until the summary arrives

    if event == "PreCompact":
        f = facts(transcript, cwd)
        folder.mkdir(parents=True, exist_ok=True)
        pending.write_text(json.dumps(f), "utf-8")
        save(folder, render(f), "precompact", session)  # a usable handoff even if the compact fails
    elif event == "PostCompact":
        f = json.loads(pending.read_text("utf-8")) if pending.exists() else facts(transcript, cwd)
        save(folder, render(f, data.get("compact_summary") or ""), "compact", session)
    elif event == "SessionEnd":
        f = facts(transcript, cwd)  # includes this session's latest compact summary, if any
        pending.unlink(missing_ok=True)
        if f["asks"] or f["files"]:
            save(folder, render(f), "end", session)
    elif event == "SessionStart":
        source = data.get("source", "")
        if source == "compact":
            if pending.exists():
                f = json.loads(pending.read_text("utf-8"))
                f["summary"] = ""  # the new summary is already in the context
                pending.unlink(missing_ok=True)
                context("Hard facts saved automatically just before this compact (luxury-context). They complement "
                        "the summary above; trust them for exact file names, commits and the task list.\n\n"
                        + render(f))
        elif source in ("startup", "clear"):
            latest = folder / "latest.md"
            if latest.exists() and time.time() - latest.stat().st_mtime < MAX_DAYS * 86400:
                context("Handoff from the previous Claude Code session in this folder, saved automatically "
                        "(luxury-context). If the user's request continues that work, carry on from it without asking "
                        "them to repeat anything; if it is a new task, ignore it.\n\n"
                        + clip(latest.read_text("utf-8"), 9000))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # a hook must never break the session
        print(f"luxury-context handoff hook: {e}", file=sys.stderr)
