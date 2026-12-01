"""bluxury-context output trimmer: a Claude Code PostToolUse hook for Bash / PowerShell (and a light one for Grep).

Short output passes through untouched. Long output is replaced, for Claude only:
  logs, tests, builds (> 6,000 characters)     first lines + last lines + every error/warning line with context
  a big dump of code (> 12,000 characters)     the outline of exactly those lines, plus the start and end of the output
The complete output is always saved to a file whose path is given, and running the same code dump again shows it all.
The command itself is never changed, so permission prompts work exactly as before.

Deliberate reads of other things (cat, head, sed -n, git diff/show/log …) are left alone, unless they are mixed with
other commands and the total is over 12,000 characters.
Turn off for one command by adding the comment  # full  to it, or for everything with BLUXURY_CONTEXT_TRIM=0
(BLUXURY_CONTEXT_GUIDE=0 turns off only the code part).
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import uuid
from pathlib import Path

import guide

LIMIT = int(os.environ.get("BLUXURY_CONTEXT_TRIM_CHARS", "6000"))
HEAD, TAIL, MAX_ERR_LINES = 30, 50, 80
WIDE = 150  # lines: a listing this long is browsing, not a precise look
LOGS = guide.STORE / "logs"
READ_WORDS = {"cat", "head", "tail", "less", "more", "type", "sed", "awk", "jq", "nl", "get-content", "gc"}
SEARCH_WORDS = {"grep", "rg", "egrep", "fgrep", "select-string", "ag", "findstr"}
NEUTRAL = {"cd", "echo", "ls", "pwd", "wc", "true", "printf", "dir", "set-location", "stat", "file", "find", "mkdir",
           "export"}
READS_FALLBACK = re.compile(r"(^|[;&|(\n]\s*)(cat|head|tail|less|more|type|sed\s+-n|awk|jq|Get-Content|gc|"
                            r"git\s+(diff|show|log|blame))\b", re.I)
LOOKUP = re.compile(r"\b(grep|rg)\b[^|]*\.(js|ts|tsx|jsx|py|go|rs|java|php|rb)\b|\bgrep -\w*r")
ERR = re.compile(r"error|exception|traceback|failed|failure|fatal|panic|denied|not found|cannot|can't|warn|✗|✕|\bFAIL", re.I)


def limit_for(cmd: str) -> int:
    """How long this command's output may be; 0 = never trim (a deliberate read)."""
    segs = guide.segments(cmd)
    if segs is None:
        return 0 if READS_FALLBACK.search(cmd) else LIMIT
    reads = searches = other = 0
    for stages in segs:
        w = stages[0]
        name = os.path.basename(w[0]).lower()
        if name in READ_WORDS or (name == "git" and any(x in ("diff", "show", "log", "blame") for x in w[1:4])):
            reads += 1
        elif name in SEARCH_WORDS or (name == "git" and "grep" in w[1:3]):
            searches += 1
        elif name not in NEUTRAL:
            other += 1
    if reads:
        return LIMIT * 2 if other else 0
    return LIMIT * 2 if searches else LIMIT


def shorten(text: str, log_path: Path, limit: int = LIMIT) -> str:
    lines = text.splitlines()
    if len(lines) <= HEAD + TAIL + 10:
        # few but long lines (minified output, search hits): every line stays, each cut to a fair share
        share = max(160, limit // max(1, len(lines)))
        out = [x if len(x) <= share else
               f"{x[:share * 2 // 3]} …[{len(x) - share} characters]… {x[-(share // 3):]}" for x in lines]
        return "\n".join(out + [f"[bluxury-context: long lines shortened; complete output saved to {log_path}]"])
    keep = set(range(HEAD)) | set(range(len(lines) - TAIL, len(lines)))
    err_lines = 0
    for i, line in enumerate(lines[HEAD:len(lines) - TAIL], start=HEAD):
        if ERR.search(line) and err_lines < MAX_ERR_LINES:
            for j in range(max(HEAD, i - 1), min(len(lines) - TAIL, i + 3)):
                if j not in keep:
                    keep.add(j)
                    err_lines += 1
    out, last = [], -1
    for i in sorted(keep):
        if i != last + 1:
            out.append(f"… [{i - last - 1} lines trimmed] …")
        out.append(lines[i][:2000])
        last = i
    dropped = len(lines) - len(keep)
    out.append(f"[bluxury-context: {dropped} of {len(lines)} lines trimmed; complete output saved to {log_path} "
               "— Read it if you need the missing part]")
    return "\n".join(out)


def save_log(cmd: str, stdout: str, stderr: str) -> Path:
    LOGS.mkdir(parents=True, exist_ok=True)
    log_path = LOGS / f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}.log"
    log_path.write_text(f"$ {cmd}\n\n{stdout}\n\n--- stderr ---\n{stderr}", "utf-8")
    for old in sorted(LOGS.glob("*.log"))[:-200]:  # keep the newest 200 logs
        old.unlink(missing_ok=True)
    return log_path


def code_dump(stdout: str, reads: list) -> str | None:
    """Start, end and outline of a big code listing ({LOG} = where the rest is), or None to leave it as it is."""
    if len(stdout) < guide.BIG or not reads:
        return None
    parts, covered, budget = [], 0, 5000
    for p, a, b in reads:
        if b and b - a < WIDE:
            continue  # a precise look at some lines: Claude already knows what it needs
        text, count, size = guide.outline(p, a, b, cap=max(400, budget))
        if size < guide.BIG // 2:
            continue
        if count >= 3:
            covered += size
            budget -= len(text)
            parts.append(f"{p.as_posix()} lines {a}-{b or 'end'}:\n{text}")
    if not parts or covered < len(stdout) * 0.6:
        return None
    new = (stdout[:1500] + f"\n… [bluxury-context: {len(stdout) - 3000:,} characters of code replaced by the outline "
           "below] …\n" + stdout[-1500:] + "\n\nOutline of the wide reads (start-end, signature):\n" +
           "\n".join(parts) + "\n[Next: find_symbol for the functions you need (several names, comma-separated), or "
           "Read with offset/limit. Complete output: {LOG} — running the same command again also shows it in full.]")
    return new if len(new) < len(stdout) * 0.6 else None


def emit(extra: dict) -> None:
    out = {"hookSpecificOutput": {"hookEventName": "PostToolUse", **extra}}
    sys.stdout.buffer.write(json.dumps(out).encode("utf-8"))


def guided(cmd: str, cwd: str, session: str, stdout: str, total: int) -> tuple[str, str]:
    """(reminder for Claude, new output): either may be empty."""
    reads = guide.code_reads(cmd, cwd)
    if not reads and not LOOKUP.search(cmd):
        return "", ""
    state = guide.load_state(session)
    note, new = guide.nudge(state), None
    if total < 28500:  # longer output was already cut by Claude Code itself
        try:
            new = code_dump(stdout, reads)
        except Exception:  # noqa: BLE001  unreadable file, no parser: leave it alone
            pass
    if new and guide.allowed_again(state, "cmd:" + cmd.strip()):
        new = None
    guide.save_state(session, state)
    return note, new or ""


def main() -> None:
    if os.environ.get("BLUXURY_CONTEXT_TRIM", "1") == "0":
        return
    data = json.loads(sys.stdin.buffer.read().decode("utf-8", errors="replace"))
    session = f"{data.get('session_id', '')}{data.get('agent_id') or ''}"
    cwd = data.get("cwd", "")
    if data.get("tool_name") == "Grep":
        if guide.ON:
            state = guide.load_state(session)
            note = guide.nudge(state)
            guide.save_state(session, state)
            if note:
                emit({"additionalContext": note})
        return
    resp = data.get("tool_response")
    cmd = str((data.get("tool_input") or {}).get("command", ""))
    if not isinstance(resp, dict) or not isinstance(resp.get("stdout"), str) or "# full" in cmd:
        return
    stdout, stderr = resp.get("stdout") or "", resp.get("stderr") or ""
    total, extra = len(stdout) + len(stderr), {}
    if guide.ON:
        note, new_out = guided(cmd, cwd, session, stdout, total)
        if note:
            extra["additionalContext"] = note
        if new_out:
            new_out = new_out.replace("{LOG}", str(save_log(cmd, stdout, stderr)))
            guide.record("code guide", cwd, len(new_out), len(stdout))
            emit({**extra, "updatedToolOutput": {**resp, "stdout": new_out}})
            return
    limit = limit_for(cmd)
    # Output at Claude Code's own cap was already cut before it reached this hook (the end, often the error, is
    # missing here). Claude Code saves such output to a file with a short preview itself, so leave it alone.
    capped = max(len(stdout), len(stderr)) >= int(os.environ.get("BASH_MAX_OUTPUT_LENGTH", "30000")) * 0.95
    if limit and total > limit and not capped:
        new, log_path = dict(resp), LOGS / "x"
        if len(stdout) > limit * 0.6:
            new["stdout"] = shorten(stdout, log_path, limit)
        if len(stderr) > limit * 0.4:
            new["stderr"] = shorten(stderr, log_path, limit)
        used = len(new["stdout"]) + len(new.get("stderr") or "")
        if used < total * 0.9:  # not worth a changed output otherwise
            real = str(save_log(cmd, stdout, stderr))
            for k in ("stdout", "stderr"):
                if isinstance(new.get(k), str):
                    new[k] = new[k].replace(f"saved to {log_path}", f"saved to {real}")
            extra["updatedToolOutput"] = new
            guide.record("trimmer", cwd, used, total)
    if extra:
        emit(extra)


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001  never break the tool call
        pass
