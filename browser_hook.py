"""bluxury-context browser saver: hooks for Claude's browsers (Claude in Chrome and the desktop app's built-in browser).

Screenshots are what browsing costs most. A screenshot stays in the chat for every later message, and a full-size
one of a wide window costs about 1,300 tokens.

  PreToolUse   a screenshot asked for without a size is taken at 0.6 scale (about a third of the tokens). The browser
               itself keeps clicks in the full-size coordinate frame and says so under the image. Explicit sizes,
               zoom and screenshots saved for the user are left exactly as asked.
  PostToolUse  accessibility trees, console and network logs over 8,000 characters (page text: 16,000) keep their start,
               their end and every error line; the full text is saved to a file whose path is given. A result that
               is exactly the same as an earlier one in this chat (a long text, or a screenshot of an unchanged
               page) is replaced by a one-line note.

BLUXURY_CONTEXT_BROWSER=0 turns all of it off; BLUXURY_CONTEXT_SHOT_SCALE sets the scale (1 = full size).
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path

import guide
from trim_hook import save_log, shorten

ON = os.environ.get("BLUXURY_CONTEXT_BROWSER", "1") != "0"
SCALE = float(os.environ.get("BLUXURY_CONTEXT_SHOT_SCALE", "0.6"))
TEXT_LIMIT = int(os.environ.get("BLUXURY_CONTEXT_BROWSER_CHARS", "8000"))
SAME_MIN = 1500  # characters: shorter repeats aren't worth a note
BROWSERS = ("claude-in-chrome", "Claude_Browser")


def is_browser(tool: str) -> bool:
    return tool.startswith("mcp__") and any(b in tool for b in BROWSERS)


def scaled(inp: dict) -> dict | None:
    """The same screenshot request at SCALE, or None when it should stay as it is."""
    if (isinstance(inp, dict) and inp.get("action") == "screenshot" and inp.get("scale") is None
            and not inp.get("save_to_disk")):
        return {**inp, "scale": SCALE}
    return None


def pre(data: dict) -> dict | None:
    if SCALE >= 1:
        return None
    tool, inp = data.get("tool_name", ""), data.get("tool_input") or {}
    if tool.endswith("__computer"):
        new = scaled(inp)
        return new
    if tool.endswith("__browser_batch") and isinstance(inp.get("actions"), list):
        changed, actions = False, []
        for a in inp["actions"]:
            new = scaled(a.get("input")) if isinstance(a, dict) and a.get("name") == "computer" else None
            actions.append({**a, "input": new} if new else a)
            changed |= bool(new)
        return {**inp, "actions": actions} if changed else None
    return None


def reading(data: dict, text: str) -> bool:
    """Page text is often the very thing being researched: it gets twice the room of logs and element trees."""
    return str(data.get("tool_name", "")).endswith("get_page_text") or text.startswith(("[get_page_text]", "Title:"))


def post(data: dict) -> list | None:
    blocks = data.get("tool_response")
    if not isinstance(blocks, list) or not blocks:
        return None
    session = f"{data.get('session_id', '')}{data.get('agent_id') or ''}"
    state = guide.load_state(session)
    seen = state.setdefault("browser", {})
    out, changed, before, after = [], False, 0, 0
    cmd = json.dumps(data.get("tool_input") or {})[:300]
    for b in blocks:
        if not isinstance(b, dict):
            out.append(b)
            continue
        if b.get("type") == "image":
            data_ = str((b.get("source") or {}).get("data", ""))
            key = "i" + hashlib.sha1(data_.encode()).hexdigest()[:16]
            if key in seen and len(data_) > 2000:
                out.append({"type": "text", "text": f"[bluxury-context: screenshot identical to the one at {seen[key]}: "
                                                    "the page has not changed]"})
                changed, before = True, before + len(data_)
                continue
            seen[key] = time.strftime("%H:%M:%S")
            out.append(b)
            continue
        text = b.get("text") if b.get("type") == "text" else None
        if not isinstance(text, str):
            out.append(b)
            continue
        key = "t" + hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:16]
        if len(text) >= SAME_MIN and key in seen:
            new = f"[bluxury-context: same {len(text):,} characters as the result at {seen[key]}; nothing changed]"
        elif len(text) > (limit := TEXT_LIMIT * (2 if reading(data, text) else 1)):
            seen[key] = time.strftime("%H:%M:%S")
            log = save_log(cmd, text, "")
            new = shorten(text, log, limit)
            if "[ref_" in text:
                new += "\n[To act on an element that was cut here, use find with its text to get its ref.]"
            if len(new) > len(text) * 0.9:
                new = text
        else:
            if len(text) >= SAME_MIN:
                seen[key] = time.strftime("%H:%M:%S")
            out.append(b)
            continue
        if new != text:
            changed, before, after = True, before + len(text), after + len(new)
        out.append({**b, "text": new})
    if len(seen) > 400:  # a long browsing chat: forget the oldest
        state["browser"] = dict(list(seen.items())[-300:])
    guide.save_state(session, state)
    if not changed:
        return None
    guide.record("browser", data.get("cwd", ""), after, before)
    return out


def main() -> None:
    if not ON:
        return
    data = json.loads(sys.stdin.buffer.read().decode("utf-8", errors="replace") or "{}")
    if not is_browser(str(data.get("tool_name", ""))):
        return
    event = data.get("hook_event_name")
    if event == "PreToolUse":
        new = pre(data)
        if new:
            guide.record("screenshot scale", data.get("cwd", ""), 0, 0)
            out = {"hookEventName": "PreToolUse", "updatedInput": new}
        else:
            return
    elif event == "PostToolUse":
        new = post(data)
        if new is None:
            return
        out = {"hookEventName": "PostToolUse", "updatedToolOutput": new}
    else:
        return
    sys.stdout.buffer.write(json.dumps({"hookSpecificOutput": out}).encode("utf-8"))


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001  never break a tool call
        pass
