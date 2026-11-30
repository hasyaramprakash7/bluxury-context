"""Who-uses-this accuracy, scored against a real language server (pyright / typescript-language-server).

  .venv/Scripts/python bench_refs.py <project> [<project> ...] [--serena <path to serena(.exe)>] [--n 40]

The answer key for each function is the language server's reference list (definition excluded), after opening
every file that mentions the name (servers without a project file only search open files). Scored per function
at the line level: precision (how many reported places are real), recall (how many real places were found) and
"perfect" (exactly the key). Compared:
  v3 text match   find_references before v4 (every line with the word)
  v4 syntax       find_references now (syntax tree + imports; exact + likely)
  Serena          find_referencing_symbols (its own language servers), when --serena is given
Set BLUXURY_CONTEXT_LSP_PYTHON / BLUXURY_CONTEXT_LSP_TS if the servers are not on PATH. Serena writes a .serena/
folder into each project: run this on copies.
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bench  # noqa: E402
import lsp  # noqa: E402
import server  # noqa: E402
from mcp_client import MCPClient  # noqa: E402

TOK = 4


def serena_lines(txt: str) -> set[tuple[str, int]]:
    """(file, line) pairs from Serena's find_referencing_symbols answer ('  > 363: …' marks the reference line)."""
    try:
        data = json.loads(txt)
    except ValueError:
        return set()
    out = set()
    if not isinstance(data, dict):
        return out
    for f, kinds in data.items():
        rel = f.replace("\\", "/")
        for items in (kinds.values() if isinstance(kinds, dict) else [kinds]):
            for it in items if isinstance(items, list) else []:
                ctx = it.get("content_around_reference", "") if isinstance(it, dict) else ""
                for m in re.finditer(r"^\s*>\s*(\d+):", ctx, re.M):
                    out.add((rel, int(m.group(1)) + 1))  # Serena numbers lines from 0
                if not ctx and isinstance(it, dict) and "body_location" in it:
                    out.add((rel, it["body_location"]["start_line"] + 1))
    return out


def score(pred: set, key: set) -> tuple[int, int, int]:
    return len(pred & key), len(pred), len(key)


def bench_project(root: str, serena: str | None, n: int) -> dict:
    root_p = Path(root).resolve()
    ix = server.get_index(str(root_p))
    ix.refresh()
    qs = []
    for q in bench.functions_with_docs(root_p, list(ix.files), n * 3):
        defs = [s for s in ix.files[q["file"]]["symbols"] if s["name"] == q["name"] and s["start"] <= q["line"] <= s["end"]]
        if defs and lsp.lang_key(q["file"]):
            qs.append((q["file"], min(defs, key=lambda s: s["end"] - s["start"])))
    qs = qs[:n]
    rows = []
    ser = None
    if serena:
        ser = MCPClient([serena, "start-mcp-server", "--project", str(root_p), "--context", "claude-code",
                         "--agent-interface", "tools", "--enable-web-dashboard", "False", "--open-web-dashboard",
                         "False", "--enable-gui-log-window", "False", "--log-level", "ERROR"], cwd=str(root_p))
    for rel, sym in qs:
        cands = ix.candidates({sym["name"]})
        t = time.time()
        key = lsp.references(root_p, rel, sym, cands, timeout=120)
        key_s = time.time() - t
        if isinstance(key, str):
            print(f"  skip {rel}:{sym['start']} {sym['qual']}: {key}")
            continue
        key = set(key)
        row = {"file": rel, "qual": sym["qual"], "key": len(key), "key_s": round(key_s, 2)}
        t = time.time()
        text = ix.references(sym["name"], "", 300)
        row["v3_ms"] = round(1000 * (time.time() - t))
        row["v3"] = score({(r, ln) for r, ln, _, _ in text}, key)
        t = time.time()
        args = {"root": str(root_p), "name": sym["qual"], "path": rel, "line": sym["start"], "limit": 300}
        out = server.tool_find_references(args)
        row["v4_ms"] = round(1000 * (time.time() - t))
        row["v4_tok"] = len(out) // TOK
        refs = ix.sem_references(rel, sym, 2000)
        v4 = {(r["file"], r["line"]) for r in refs if r["conf"] in ("exact", "likely")}
        row["v4"] = score(v4, key)
        row["v4_miss"] = sorted(key - v4)[:5]
        row["v4_extra"] = sorted(v4 - key)[:5]
        if ser:
            t = time.time()
            try:
                txt = ser.call("find_referencing_symbols", {"name_path": sym["qual"].replace(".", "/"),
                                                            "relative_path": rel})
            except Exception as e:  # noqa: BLE001
                txt = f"ERROR {e}"
            row["serena_ms"] = round(1000 * (time.time() - t))
            row["serena_tok"] = len(txt) // TOK
            row["serena"] = score(serena_lines(txt), key)
        rows.append(row)
    if ser:
        ser.close()
    return {"project": root_p.name, "rows": rows}


def summary(rows: list[dict], side: str) -> dict:
    rows = [r for r in rows if side in r]
    hit = sum(r[side][0] for r in rows)
    pred = sum(r[side][1] for r in rows)
    key = sum(r[side][2] for r in rows)
    perfect = sum(1 for r in rows if r[side][0] == r[side][1] == r[side][2])
    return {"n": len(rows), "precision": hit / pred if pred else 1.0, "recall": hit / key if key else 1.0,
            "perfect": perfect}


def main(argv):
    if not argv or argv[0].startswith("--"):
        print(__doc__)
        return
    serena = argv[argv.index("--serena") + 1] if "--serena" in argv else None
    n = int(argv[argv.index("--n") + 1]) if "--n" in argv else 40
    roots = [a for i, a in enumerate(argv) if not a.startswith("--") and (i == 0 or argv[i - 1] not in ("--serena", "--n"))]
    allr = []
    for root in roots:
        res = bench_project(root, serena, n)
        allr.append(res)
        rows = res["rows"]
        print(f"\n{res['project']}: {len(rows)} functions, {sum(r['key'] for r in rows)} real references (answer key)")
        print(f"  {'':16}{'precision':>11}{'recall':>9}{'perfect':>10}{'ms/call':>9}{'tokens':>8}")
        for side, lab, ms, tok in (("v3", "v3 text match", "v3_ms", None), ("v4", "v4 syntax", "v4_ms", "v4_tok"),
                                   ("serena", "Serena", "serena_ms", "serena_tok")):
            if not any(side in r for r in rows):
                continue
            s = summary(rows, side)
            avg_ms = sum(r[ms] for r in rows if ms in r) / max(1, len(rows))
            avg_tok = sum(r[tok] for r in rows if tok in r) / max(1, len(rows)) if tok else 0
            print(f"  {lab:16}{s['precision']:>10.0%}{s['recall']:>9.0%}{s['perfect']:>6}/{s['n']:<3}{avg_ms:>9.0f}"
                  f"{(f'{avg_tok:.0f}' if tok else '-'):>8}")
    out = Path(__file__).parent / "bench_refs_results.json"
    out.write_text(json.dumps(allr, indent=1), "utf-8")
    print(f"\nsaved {out.name}")


if __name__ == "__main__":
    main(sys.argv[1:])
