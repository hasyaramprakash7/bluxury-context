"""Shared by the hooks: which code files a command reads, their outlines, and a little memory per session.

Only big reads of code matter here. The rules are deliberately cautious: anything not clearly understood is left
alone, every guided read can be had in full by simply asking again, and after three such repeats in one session
guidance stops for that session. BLUXURY_CONTEXT_GUIDE=0 turns it off.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import time
from pathlib import Path

import home  # noqa: E402

STORE = home.store()
ON = os.environ.get("BLUXURY_CONTEXT_GUIDE", "1") != "0"
BIG = int(os.environ.get("BLUXURY_CONTEXT_GUIDE_CHARS", "12000"))  # characters: about 3,000 tokens
MAX_OVERRIDES, NUDGE_EVERY, MAX_NUDGES = 3, 8, 3
CODE = set(".py .pyi .js .jsx .mjs .cjs .ts .tsx .mts .cts .vue .svelte .go .rs .java .kt .kts .scala .cs .cpp .cc .cxx "
           ".c .h .hpp .php .rb .swift .lua .ex .exs .dart".split())
PASS_THROUGH = {"head", "tail", "cut", "cat", "nl", "fold", "less", "more"}  # filters that still show the code itself


# ------------------------------------------------------------------ session memory
def _state_file(session: str) -> Path:
    return STORE / "state" / (hashlib.sha1(session.encode()).hexdigest()[:16] + ".json")


def load_state(session: str) -> dict:
    try:
        return json.loads(_state_file(session).read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(session: str, state: dict) -> None:
    f = _state_file(session)
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(state), "utf-8")
        os.replace(tmp, f)
    except OSError:
        pass


def prune_state(days: float = 7) -> None:
    for f in (STORE / "state").glob("*"):
        try:
            if time.time() - f.stat().st_mtime > days * 86400:
                f.unlink()
        except OSError:
            pass


def allowed_again(state: dict, key: str) -> bool:
    """True when this read must go through untouched: guidance is off, or the same thing was asked for again."""
    if state.get("overrides", 0) >= MAX_OVERRIDES:
        return True
    guided = state.setdefault("guided", {})
    if key in guided:
        if guided[key] == 1:  # first repeat: Claude really wanted it
            guided[key] = 2
            state["overrides"] = state.get("overrides", 0) + 1
        return True
    guided[key] = 1
    return False


def record(tool: str, cwd: str, used: int, instead: int) -> None:
    if os.environ.get("BLUXURY_CONTEXT_STATS") == "0":
        return
    try:
        STORE.mkdir(parents=True, exist_ok=True)
        line = {"t": int(time.time()), "tool": tool, "cwd": cwd, "used": used, "instead": instead}
        with open(STORE / "stats.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")
    except OSError:
        pass


# ------------------------------------------------------------------ understanding a shell command
def segments(cmd: str) -> list[list[list[str]]] | None:
    """Commands of a line, each a list of its pipe stages, each a list of words. None when not safely readable."""
    if "<<" in cmd or "$(" in cmd or "`" in cmd:
        return None
    lex = shlex.shlex(cmd.replace("\r", "").replace("\\\n", " ").replace("\n", " ; "), posix=True,
                      punctuation_chars=";&|<>")
    lex.whitespace_split = True
    lex.commenters = ""
    out, stages, words = [], [], []
    try:
        toks = list(lex)
    except ValueError:
        return None
    for t in toks + [";"]:
        if t == "|":
            stages.append(words)
            words = []
        elif t and not t.strip(";&|"):
            stages.append(words)
            if any(stages):
                out.append([s for s in stages if s])
            stages, words = [], []
        else:
            words.append(t)
    return out


def to_path(p: str, cwd: Path) -> Path:
    if os.name == "nt":
        m = re.match(r"^/([a-zA-Z])(/|$)", p)  # Git Bash: /c/Users -> C:/Users
        if m:
            p = f"{m.group(1)}:/{p[3:]}"
    if p.startswith("~"):
        p = os.path.expanduser(p)
    q = Path(p)
    return q if q.is_absolute() else cwd / q


def is_code(p: Path) -> bool:
    return p.suffix.lower() in CODE and p.is_file()


def code_reads(cmd: str, cwd: str) -> list[tuple[Path, int, int]]:
    """(file, first line, last line) of every piece of code the command prints as it is; last 0 = to the end."""
    segs = segments(cmd)
    if not segs:
        return []
    here, found = Path(cwd or "."), []
    for stages in segs:
        words = stages[0]
        name = os.path.basename(words[0])
        if name in ("cd", "pushd", "Set-Location") and len(words) > 1:
            here = to_path(words[1], here)
            continue
        if any(os.path.basename(s[0]) not in PASS_THROUGH and not (s[0] == "sed" and "-n" in s) for s in stages[1:]):
            continue  # | grep, | wc, | python …: not a plain listing
        if any(w in (">", ">>") for s in stages for w in s):
            continue
        ranges, files, args = [(1, 0)], [], words[1:]
        if name in ("cat", "nl", "Get-Content", "gc", "type"):
            if "-TotalCount" in args or "-Tail" in args:
                continue
            files = [a for a in args if not a.startswith("-")]
        elif name == "sed" and "-n" in args:
            rest = [a for a in args if a != "-n"]
            spans = re.findall(r"(\d+),(\d+|\$)p", rest[0]) if rest else []
            if not spans:
                continue
            ranges = [(int(a), 0 if b == "$" else int(b)) for a, b in spans]
            files = rest[1:]
        elif name == "head":
            m = re.search(r"-(?:n\s*)?(\d+)(?=\s|$)", " ".join(args))
            files = [a for a in args if not a.startswith("-") and not a.isdigit()]
            ranges = [(1, int(m.group(1)) if m else 10)]
        for f in files:
            p = to_path(f, here)
            if is_code(p):
                found += [(p, a, b) for a, b in ranges]
    return found


# ------------------------------------------------------------------ outlines
def outline(p: Path, start: int = 1, end: int = 0, cap: int = 4000) -> tuple[str, int, int]:
    """(outline of those lines, number of symbols in it, characters of those lines)."""
    import server  # tree-sitter loads only when a big read really happens
    text = p.read_text("utf-8", errors="replace")
    lines = text.splitlines()
    last = min(end or len(lines), len(lines))
    size = sum(len(x) + 1 for x in lines[start - 1:last])
    symbols, _ = server.parse_symbols(p.name, text)
    part = [s for s in symbols if s["start"] <= last and s["end"] >= start]
    body, shown = [], 0
    for row in server.outline_rows(part):
        if shown + len(row) > cap:
            body.append("  … (more: outline tool)")
            break
        body.append(row)
        shown += len(row) + 1
    return "\n".join(body), len(part), size


# ------------------------------------------------------------------ the reminder when Claude drifts back to plain reads
NUDGE = ("bluxury-context: the last {n} code lookups were plain reads/greps. find_symbol returns just one function "
         "(several names at once, comma-separated), find_references the real uses of a name, search_code answers "
         "plain-English questions. If a tool isn't loaded: ToolSearch \"bluxury find_symbol\".")


def nudge(state: dict) -> str:
    """Counts a plain code lookup; returns a reminder now and then, never more than MAX_NUDGES per session."""
    try:
        used = (STORE / "last_tool").stat().st_mtime
    except OSError:
        used = 0
    if used > state.get("since", 0):
        state["lookups"] = 0
    state["since"] = time.time()
    state["lookups"] = state.get("lookups", 0) + 1
    if state["lookups"] % NUDGE_EVERY or state.get("nudges", 0) >= MAX_NUDGES:
        return ""
    state["nudges"] = state.get("nudges", 0) + 1
    return NUDGE.format(n=state["lookups"])
