"""bluxury-context read guide: a Claude Code PreToolUse hook for Read.

The first time Claude asks for a big code file as a whole, it gets the file's outline (every function with its line
numbers) instead, and reads the lines it needs. Asking for the same file again always works: nothing is ever
locked. Reads with offset/limit, small files, text, data and images are never touched.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import guide


def main() -> None:
    if not guide.ON:
        return
    data = json.loads(sys.stdin.buffer.read().decode("utf-8", errors="replace") or "{}")
    inp = data.get("tool_input") or {}
    if data.get("tool_name") != "Read" or inp.get("offset") or inp.get("limit") or not inp.get("file_path"):
        return
    p = guide.to_path(str(inp["file_path"]), Path(data.get("cwd") or "."))
    if not guide.is_code(p) or p.stat().st_size < guide.BIG:
        return
    text, count, size = guide.outline(p, cap=6000)
    if count < 4 or len(text) > size * 0.4:
        return
    session = f"{data.get('session_id', '')}{data.get('agent_id') or ''}"
    state = guide.load_state(session)
    again = guide.allowed_again(state, f"read:{str(p).lower()}")
    guide.save_state(session, state)
    if again:
        return
    reason = (f"bluxury-context: {p.name} is large (~{size // 4:,} tokens), so here is its outline instead "
              "(start-end, signature). Read only the lines you need (offset/limit), or use find_symbol for one "
              f"function. If you really need the whole file, call Read on it again.\n{text}")
    guide.record("read guide", data.get("cwd", ""), len(reason), size)
    out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                  "permissionDecisionReason": reason}}
    sys.stdout.buffer.write(json.dumps(out).encode("utf-8"))


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001  never break a tool call
        pass
