"""Measures bluxury-context on real projects, so savings are numbers and not guesses.

  py -3.11 bench.py search  <project> [<project> ...]   accuracy + tokens of search_code vs reading whole files
  py -3.11 bench.py trim    <project> -- <command>      what the trimmer does to a real command's output
  py -3.11 bench.py questions <project> <questions.json> hand-written questions: [{"q":..., "file":..., "must":...}]

Search test, automatic part: every function that has a docstring/comment becomes a question (the comment text,
with the function's own name removed); the answer is the file and line of that function. A hit means one of the
returned chunks covers that line. Tokens are estimated as characters / 4.
Caveat: the comment text is also inside the indexed code, which makes this test easier than real questions —
that is why the hand-written questions exist too.
"""
from __future__ import annotations

import ast
import json
import random
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import server  # noqa: E402

TOK = 4  # characters per token (rough, typical for code)


def functions_with_docs(root: Path, files: list[str], limit: int) -> list[dict]:
    found = []
    for rel in files:
        p = root / rel
        try:
            text = p.read_text("utf-8", errors="replace")
        except OSError:
            continue
        if rel.endswith(".py"):
            try:
                tree = ast.parse(text)
            except SyntaxError:
                continue
            for n in ast.walk(tree):
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    doc = (ast.get_docstring(n) or "").split("\n")[0]
                    if len(doc.split()) >= 5:
                        found.append({"file": rel, "line": n.lineno, "name": n.name, "doc": doc})
        elif rel.endswith((".js", ".jsx", ".ts", ".tsx", ".mjs")):
            lines = text.splitlines()
            for i, line in enumerate(lines):
                m = re.match(r"\s*(?:export\s+)?(?:async\s+)?function\s+(\w+)|\s*(?:export\s+)?(?:const|let)\s+(\w+)\s*=\s*(?:async\s*)?\(", line)
                if not m or i == 0:
                    continue
                j, doc = i - 1, []
                while j >= 0 and re.match(r"\s*(//|\*|/\*\*)", lines[j]):
                    doc.insert(0, re.sub(r"^\s*(//+|/\*\*|\*/?|\*)\s?", "", lines[j]).strip())
                    j -= 1
                doc_s = " ".join(d for d in doc if d and not d.startswith("@"))
                if len(doc_s.split()) >= 5:
                    found.append({"file": rel, "line": i + 1, "name": m.group(1) or m.group(2), "doc": doc_s[:200]})
    random.Random(7).shuffle(found)
    return found[:limit]


def strip_name(doc: str, name: str) -> str:
    parts = {p.lower() for p in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+", name)} | {name.lower()}
    return " ".join(w for w in doc.split() if re.sub(r"\W", "", w.lower()) not in parts) or doc


K = int(__import__("os").environ.get("BENCH_K", "6"))


def returned_text(ix, res, query, max_lines=40):
    return "\n\n".join(f"── {r}:{s}-{e} [{y}]\n{b}" for r, s, e, y, b in server.render(ix, res, query, max_lines))


def covers(ix, res, rel, line, query, max_lines=40):
    return any(r == rel and s <= line <= e for r, s, e, _, _ in server.render(ix, res, query, max_lines))


def contains(ix, res, rel, must, query, max_lines=40):
    return any(r == rel and must in b for r, _, _, _, b in server.render(ix, res, query, max_lines))


def search_bench(roots: list[str], per_project=30, k=K):
    total = {"q": 0, "hit": 0, "hit_kw": 0, "tok_tool": 0, "tok_file": 0, "sym": 0}
    for root_s in roots:
        ix = server.get_index(root_s)
        t0 = time.time()
        ix.refresh()
        if ix._worker:
            ix._worker.join()
        files = list(ix.files)
        qs = functions_with_docs(ix.root, files, per_project)
        stats = {"q": 0, "hit": 0, "hit_kw": 0, "tok_tool": 0, "tok_file": 0, "ms": 0, "sym": 0}
        for q in qs:
            query = strip_name(q["doc"], q["name"])
            t = time.time()
            res = ix.search(query, k)
            stats["ms"] += (time.time() - t) * 1000
            ix.embedding_ok = False  # same question, keyword-only, to show what the embeddings add
            res_kw = ix.search(query, k)
            ix.embedding_ok = True
            stats["q"] += 1
            stats["hit"] += covers(ix, res, q["file"], q["line"], query)
            stats["hit_kw"] += covers(ix, res_kw, q["file"], q["line"], query)
            stats["tok_tool"] += len(returned_text(ix, res, query)) // TOK
            stats["tok_file"] += len((ix.root / q["file"]).read_text("utf-8", errors="replace")) // TOK
            hits = ix.find_symbol(q["name"])  # exact lookup when the name is known
            stats["sym"] += any(r == q["file"] and s["start"] <= q["line"] <= s["end"] for r, s in hits[:5])
        n = max(stats["q"], 1)
        print(f"\n{ix.root.name}: {len(files)} files, {ix.status()['chunks']} chunks, indexed in {time.time() - t0:.0f}s")
        print(f"  questions {stats['q']} | found (hybrid) {stats['hit']}/{n} = {stats['hit'] / n:.0%}"
              f" | keyword-only {stats['hit_kw']}/{n} = {stats['hit_kw'] / n:.0%}")
        print(f"  find_symbol(name) exact: {stats['sym']}/{n} = {stats['sym'] / n:.0%}")
        print(f"  tokens per question: search_code {stats['tok_tool'] // n:,} vs whole file {stats['tok_file'] // n:,}"
              f" | avg search time {stats['ms'] / n:.0f} ms")
        for key in total:
            total[key] += stats[key]
    n = max(total["q"], 1)
    print(f"\nALL: {total['q']} questions | found {total['hit'] / n:.0%} (keyword-only {total['hit_kw'] / n:.0%})"
          f" | find_symbol exact {total['sym'] / n:.0%}"
          f" | tokens {total['tok_tool'] // n:,} vs {total['tok_file'] // n:,} per question"
          f" = {1 - total['tok_tool'] / max(total['tok_file'], 1):.0%} fewer")


def questions_bench(root_s: str, qfile: str, k=K):
    ix = server.get_index(root_s)
    ix.refresh()
    if ix._worker:
        ix._worker.join()
    qs = json.loads(Path(qfile).read_text("utf-8"))
    hit = hit_kw = tool = whole = 0
    for q in qs:
        res = ix.search(q["q"], k)
        ix.embedding_ok = False
        res_kw = ix.search(q["q"], k)
        ix.embedding_ok = True
        ok = contains(ix, res, q["file"], q["must"], q["q"])
        ok_kw = contains(ix, res_kw, q["file"], q["must"], q["q"])
        hit += ok
        hit_kw += ok_kw
        tool += len(returned_text(ix, res, q["q"])) // TOK
        whole += len((ix.root / q["file"]).read_text("utf-8", errors="replace")) // TOK
        print(f"  {'✓' if ok else '✗'} {'(kw ✓)' if ok_kw else '(kw ✗)'} {q['q']}")
    n = len(qs)
    print(f"\nhand-written: found {hit}/{n} = {hit / n:.0%} (keyword-only {hit_kw / n:.0%}) | tokens {tool // n:,} vs "
          f"whole file {whole // n:,} per question = {1 - tool / max(whole, 1):.0%} fewer")


def trim_bench(root: str, cmd: str):
    import trim_hook
    t = time.time()
    p = subprocess.run(cmd, cwd=root, shell=True, capture_output=True, text=True, encoding="utf-8", errors="replace")
    secs = time.time() - t
    out, err = p.stdout, p.stderr
    cap = 30000  # Claude Code's default cap: the hook only ever sees the first 30,000 characters
    seen_out, seen_err = out[:cap], err[:cap]
    data = {"tool_name": "Bash", "tool_input": {"command": cmd},
            "tool_response": {"stdout": seen_out, "stderr": seen_err, "interrupted": False, "isImage": False}}
    r = subprocess.run([sys.executable, str(Path(__file__).parent / "trim_hook.py")], input=json.dumps(data).encode(),
                       capture_output=True)
    before = len(seen_out) + len(seen_err)
    if r.stdout.strip():
        new = json.loads(r.stdout)["hookSpecificOutput"]["updatedToolOutput"]
        after = len(new["stdout"]) + len(new["stderr"])
        err_lines = [l for l in (seen_out + "\n" + seen_err).splitlines() if trim_hook.ERR.search(l)]
        kept = sum(1 for l in err_lines if l[:2000] in new["stdout"] + new["stderr"])
        verdict = f"trimmed {before:,} → {after:,} chars ({1 - after / before:.0%} fewer); error/warning lines kept {kept}/{len(err_lines)}"
    elif before >= cap * 0.95:
        verdict = f"{before:,} chars: left to Claude Code's own save-to-file (already cut before the hook)"
    else:
        verdict = f"{before:,} chars: unchanged (short, or a deliberate read)"
    print(f"  [{secs:.0f}s, exit {p.returncode}] {cmd}\n      {verdict}")


if __name__ == "__main__":
    a = sys.argv[1:]
    if a and a[0] == "search":
        search_bench(a[1:])
    elif a and a[0] == "questions":
        questions_bench(a[1], a[2])
    elif a and a[0] == "trim" and "--" in a:
        trim_bench(a[1], " ".join(a[a.index("--") + 1:]))
    else:
        print(__doc__)
