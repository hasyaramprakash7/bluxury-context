"""luxury-context output trimmer: a Claude Code PostToolUse hook for Bash / PowerShell.

Short output passes through untouched. Long output (default > 6,000 characters) is replaced, for Claude only, by:
the first lines + the last lines + every error/warning line with a little context, and the path of a file that
holds the complete output. The command itself is never changed, so permission prompts work exactly as before.

Never trims deliberate reads (cat, head, tail, sed -n, type, Get-Content, git diff/show/log, less, more).
Turn off for one command by adding the comment  # full  to it, or for everything with LUXURY_CONTEXT_TRIM=0.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

LIMIT = int(os.environ.get("LUXURY_CONTEXT_TRIM_CHARS", "6000"))
HEAD, TAIL, MAX_ERR_LINES = 30, 50, 80
LOGS = Path(os.environ.get("LUXURY_CONTEXT_HOME") or Path.home() / ".luxury-context") / "logs"
READS = re.compile(r"(^|[;&|(]\s*)(cat|head|tail|less|more|type|sed\s+-n|awk|jq|Get-Content|gc|git\s+(diff|show|log|blame))\b", re.I)
ERR = re.compile(r"error|exception|traceback|failed|failure|fatal|panic|denied|not found|cannot|can't|warn|✗|✕|\bFAIL", re.I)


def shorten(text: str, log_path: Path) -> str:
    lines = text.splitlines()
    if len(lines) <= HEAD + TAIL + 10:
        # few but very long lines (minified output): cut by characters instead
        return text[:LIMIT // 2] + f"\n… [{len(text) - LIMIT:,} characters trimmed; full output: {log_path}] …\n" + text[-LIMIT // 2:]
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
    out.append(f"[luxury-context: {dropped} of {len(lines)} lines trimmed; complete output saved to {log_path} "
               "— Read it if you need the missing part]")
    return "\n".join(out)


def main() -> None:
    if os.environ.get("LUXURY_CONTEXT_TRIM", "1") == "0":
        return
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8", errors="replace"))
    except Exception:  # noqa: BLE001  never break the tool call
        return
    resp = data.get("tool_response")
    cmd = str((data.get("tool_input") or {}).get("command", ""))
    if not isinstance(resp, dict) or not isinstance(resp.get("stdout"), str):
        return
    if READS.search(cmd) or "# full" in cmd:
        return
    stdout, stderr = resp.get("stdout") or "", resp.get("stderr") or ""
    if len(stdout) + len(stderr) <= LIMIT:
        return
    # Output at Claude Code's own cap was already cut before it reached this hook (the end, often the error, is
    # missing here). Claude Code saves such output to a file with a short preview itself, so leave it alone.
    if max(len(stdout), len(stderr)) >= int(os.environ.get("BASH_MAX_OUTPUT_LENGTH", "30000")) * 0.95:
        return
    LOGS.mkdir(parents=True, exist_ok=True)
    log_path = LOGS / time.strftime("%Y%m%d-%H%M%S.log")
    log_path.write_text(f"$ {cmd}\n\n{stdout}\n\n--- stderr ---\n{stderr}", "utf-8")
    for old in sorted(LOGS.glob("*.log"))[:-200]:  # keep the newest 200 logs
        old.unlink(missing_ok=True)
    new = dict(resp)
    if len(stdout) > LIMIT * 0.6:
        new["stdout"] = shorten(stdout, log_path)
    if len(stderr) > LIMIT * 0.4:
        new["stderr"] = shorten(stderr, log_path)
    out = {"hookSpecificOutput": {"hookEventName": "PostToolUse", "updatedToolOutput": new}}
    sys.stdout.buffer.write(json.dumps(out).encode("utf-8"))
    try:  # for savings_report.py: what Claude would have read without the trim
        with open(LOGS.parent / "stats.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"t": int(time.time()), "tool": "trimmer", "cwd": data.get("cwd", ""),
                                 "used": len(new["stdout"]) + len(new.get("stderr") or ""),
                                 "instead": len(stdout) + len(stderr)}) + "\n")
    except OSError:
        pass


if __name__ == "__main__":
    main()
