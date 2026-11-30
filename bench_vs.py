"""Head-to-head: bluxury-context vs Serena (or any MCP server with the same kind of tools), over real MCP stdio,
on the same project, the same questions, with each tool's default settings.

  .venv/Scripts/python bench_vs.py <project> [<project> ...] --serena <path to serena(.exe)> [--n 40]

Serena writes a .serena/ folder into each project: run this on copies.

Questions come from the project itself (bench.functions_with_docs): functions with a doc comment. For each one:
  A. find by name   luxury find_symbol{name}          vs  Serena find_symbol{name_path_pattern, include_body}
                    hit = the answer contains the function's file and its definition line
  B. file overview  luxury outline{path}              vs  Serena get_symbols_overview{relative_path, depth=1}
                    hit = the function's name is listed
  C. who uses it    luxury find_references{name}      vs  Serena find_referencing_symbols{name_path, relative_path}
                    (no ground truth: tokens, time and number of places reported only)
Tokens = characters / 4. Times are wall clock per call, after a warm-up call that also measures cold start.
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bench  # noqa: E402
import server  # noqa: E402
from mcp_client import MCPClient  # noqa: E402

TOK = 4


def norm(s: str) -> str:
    return s.replace("\\\\", "/").replace("\\", "/")


def plain(txt: str) -> str:
    """JSON answers (Serena's) decoded to plain text, so escaped quotes/newlines don't cause false misses."""
    try:
        data = json.loads(txt)
    except ValueError:
        return txt
    parts = []

    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                parts.append(str(k))
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
        else:
            parts.append(str(x))
    walk(data)
    return "\n".join(parts)


def count_places(txt: str) -> int:
    """Number of reference locations in an answer: '  12: …' lines (luxury) or JSON entries with a line (Serena)."""
    try:
        data = json.loads(txt)
    except ValueError:
        return len(re.findall(r"^\s*\d+[ :]", txt, re.M))
    n = 0

    def walk(x):
        nonlocal n
        if isinstance(x, dict):
            if any(k in x for k in ("line", "start_line", "body_location", "content_around_reference")):
                n += 1
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v) if isinstance(v, (dict, list)) else None
            n += sum(1 for v in x if isinstance(v, str))
    walk(data)
    return n


def run_side(client: MCPClient, calls: list[tuple[str, dict]]) -> list[tuple[str, float]]:
    out = []
    for name, args in calls:
        t = time.time()
        try:
            text = client.call(name, args)
        except Exception as e:  # count a failed call as a miss
            text = f"ERROR {e}"
        out.append((text, time.time() - t))
    return out


def bench_project(root: str, serena: str, n: int) -> dict:
    root_p = Path(root).resolve()
    ix = server.get_index(str(root_p))
    t = time.time()
    ix.refresh()
    lux_index_s = time.time() - t
    qs = bench.functions_with_docs(root_p, list(ix.files), n)
    lines = {}
    for q in qs:
        src = (root_p / q["file"]).read_text("utf-8", errors="replace").splitlines()
        lines[(q["file"], q["line"])] = src[q["line"] - 1].strip()

    lux_cmd = [sys.executable, str(Path(__file__).parent / "server.py")]
    ser_cmd = [serena, "start-mcp-server", "--project", str(root_p), "--context", "claude-code", "--agent-interface",
               "tools", "--enable-web-dashboard", "False", "--open-web-dashboard", "False",
               "--enable-gui-log-window", "False", "--log-level", "ERROR"]
    result = {"project": root_p.name, "files": len(ix.files), "questions": len(qs), "lux_index_s": lux_index_s}
    for side, cmd in (("luxury", lux_cmd), ("serena", ser_cmd)):
        t = time.time()
        c = MCPClient(cmd, cwd=str(root_p), env={"BLUXURY_CONTEXT_ROOT": str(root_p), "PYTHONIOENCODING": "utf-8"})
        first = qs[0]
        warm = ("find_symbol", {"name": first["name"]}) if side == "luxury" else \
            ("find_symbol", {"name_path_pattern": first["name"], "include_body": True})
        run_side(c, [warm])
        cold = time.time() - t
        if side == "luxury":
            a = [("find_symbol", {"name": q["name"]}) for q in qs]
            b = [("outline", {"path": q["file"]}) for q in qs]
            cc = [("find_references", {"name": q["name"], "path": q["file"], "line": q["line"]}) for q in qs[:15]]
        else:
            a = [("find_symbol", {"name_path_pattern": q["name"], "include_body": True}) for q in qs]
            b = [("get_symbols_overview", {"relative_path": q["file"], "depth": 1}) for q in qs]
            cc = [("find_referencing_symbols", {"name_path": q["name"], "relative_path": q["file"]}) for q in qs[:15]]
        ra, rb, rc = run_side(c, a), run_side(c, b), run_side(c, cc)
        rb2 = run_side(c, [("outline", {"path": q["file"], "names_only": True}) for q in qs]) if side == "luxury" else rb
        c.close()
        def found(q, txt):
            # the definition line, without keywords some tools leave out of the body (Serena drops "export const ")
            txt = plain(txt)
            core = re.sub(r"^((export|default|const|let|var|async|public|private|static)\s+)+", "",
                          lines[(q["file"], q["line"])])[:50]
            return norm(q["file"]) in norm(txt) and core in txt
        hit_a = sum(1 for q, (txt, _) in zip(qs, ra) if found(q, txt))
        misses = [q["name"] for q, (txt, _) in zip(qs, ra) if not found(q, txt)]
        hit_b = sum(1 for q, (txt, _) in zip(qs, rb) if re.search(rf"\b{re.escape(q['name'])}\b", plain(txt)))
        places = [count_places(txt) for txt, _ in rc]
        result[side] = {
            "cold_start_s": round(cold, 1),
            "find_hit": hit_a, "find_tok": sum(len(t) for t, _ in ra) // TOK // max(len(qs), 1),
            "find_ms": round(1000 * sum(s for _, s in ra) / max(len(ra), 1)),
            "outline_hit": hit_b, "outline_tok": sum(len(t) for t, _ in rb) // TOK // max(len(qs), 1),
            "outline_ms": round(1000 * sum(s for _, s in rb) / max(len(rb), 1)),
            "names_hit": sum(1 for q, (txt, _) in zip(qs, rb2) if re.search(rf"\b{re.escape(q['name'])}\b", plain(txt))),
            "names_tok": sum(len(t) for t, _ in rb2) // TOK // max(len(qs), 1),
            "refs_tok": sum(len(t) for t, _ in rc) // TOK // max(len(rc), 1),
            "refs_ms": round(1000 * sum(s for _, s in rc) / max(len(rc), 1)),
            "refs_places": sum(places),
            "errors": sum(1 for t, _ in ra + rb + rc if t.startswith("ERROR") or "Error executing tool" in t),
        }
        result[side]["find_misses"] = misses[:15]
        result[side]["samples"] = {"find": ra[0][0][:600], "outline": rb[0][0][:600], "refs": rc[0][0][:600]}
    return result


def main(argv):
    if "--serena" not in argv:
        print(__doc__)
        return
    serena = argv[argv.index("--serena") + 1]
    n = int(argv[argv.index("--n") + 1]) if "--n" in argv else 40
    roots = [a for i, a in enumerate(argv) if not a.startswith("--") and (i == 0 or argv[i - 1] not in ("--serena", "--n"))]
    all_res = []
    for root in roots:
        r = bench_project(root, serena, n)
        all_res.append(r)
        q = r["questions"]
        print(f"\n{r['project']}: {r['files']} files, {q} questions (luxury index build {r['lux_index_s']:.0f}s)")
        print(f"  {'':22}{'bluxury-context':>18}{'Serena':>18}")
        for key, lab in (("cold_start_s", "cold start (s)"), ("find_hit", "find by name: found"),
                         ("find_tok", "  tokens / answer"), ("find_ms", "  ms / call"),
                         ("outline_hit", "file overview: listed"), ("outline_tok", "  tokens / answer"),
                         ("outline_ms", "  ms / call"), ("names_hit", "names-only overview"),
                         ("names_tok", "  tokens / answer"), ("refs_tok", "who uses it: tokens"), ("refs_ms", "  ms / call"),
                         ("refs_places", "  places listed"), ("errors", "errors")):
            a, b = r["luxury"][key], r["serena"][key]
            fmt = (lambda v: f"{v}/{q} = {v / q:.0%}") if key.endswith("_hit") else (lambda v: f"{v:,}")
            print(f"  {lab:22}{fmt(a):>18}{fmt(b):>18}")
    out = Path(__file__).parent / "bench_vs_results.json"
    out.write_text(json.dumps(all_res, indent=1), "utf-8")
    print(f"\nsaved {out.name}")


if __name__ == "__main__":
    main(sys.argv[1:])
