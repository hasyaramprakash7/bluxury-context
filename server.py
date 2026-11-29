"""cheap-context: a local MCP server that lets Claude fetch only the relevant pieces of a codebase.

search_code  hybrid search (keyword BM25 + local embeddings from Ollama's nomic-embed-text), returns small chunks
             with file:line ranges instead of whole files.
index_status shows how much of the project is indexed.

Standard library only (no pip needed). Talks MCP over stdio (newline-delimited JSON-RPC).
The index lives in %LOCALAPPDATA%\\cheap-context\\, never inside your project.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from collections import Counter
from pathlib import Path

OLLAMA = os.environ.get("CHEAP_CONTEXT_OLLAMA", "http://127.0.0.1:11434")
EMBED_MODEL = os.environ.get("CHEAP_CONTEXT_EMBED_MODEL", "nomic-embed-text")
STORE = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "cheap-context"
CHUNK_LINES, OVERLAP = 60, 10
MAX_FILE_BYTES, MAX_FILES = 300_000, 6000
SKIP_DIRS = {"node_modules", ".git", "dist", "build", ".venv", "venv", "__pycache__", ".next", ".vite", "coverage",
             ".mypy_cache", ".pytest_cache", "target", "out", ".idea", ".vscode"}
TEXT_EXT = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".json", ".md", ".html", ".css", ".scss", ".java",
            ".kt", ".go", ".rs", ".c", ".h", ".cpp", ".hpp", ".cs", ".php", ".rb", ".swift", ".sql", ".yml", ".yaml",
            ".toml", ".ini", ".cfg", ".sh", ".ps1", ".bat", ".txt", ".xml", ".vue", ".svelte", ".dart", ".lua"}
VEC_WEIGHT = float(os.environ.get("CHEAP_CONTEXT_VEC_WEIGHT", "0.5"))
DATA_WEIGHT = float(os.environ.get("CHEAP_CONTEXT_DATA_WEIGHT", "0.8"))
DATA_EXT = {".json", ".yml", ".yaml", ".toml", ".txt", ".md", ".xml", ".ini", ".cfg"}
STOP = set("a an the is are was were be been of to in on at for by with from and or not it this that these those "
           "how what where when which who why does do did can could should would will i you we they my our your "
           "get gets make makes use used using there here into out up down its it's than then so if".split())
SKIP_FILES = re.compile(r"(package-lock\.json|yarn\.lock|pnpm-lock\.yaml|\.min\.(js|css)|\.map)$", re.I)

try:  # optional speed-up; works without it
    import numpy as np
except Exception:  # noqa: BLE001
    np = None


def log(*a):
    print("[cheap-context]", *a, file=sys.stderr, flush=True)


def tokens(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]*|\d+", text):
        out.append(w.lower())
        parts = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+", w)  # split camelCase / snake_case
        if len(parts) > 1:
            out += [p.lower() for p in parts]
        elif "_" in w:
            out += [p.lower() for p in w.split("_") if p]
    return out


def embed(texts: list[str]) -> list[list[float]] | None:
    try:
        req = urllib.request.Request(f"{OLLAMA}/api/embed", data=json.dumps({"model": EMBED_MODEL, "input": texts}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.load(r)["embeddings"]
    except Exception as exc:  # noqa: BLE001  Ollama off -> keyword search only
        log("embedding unavailable:", exc)
        return None


def norm(v):
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


class Index:
    def __init__(self, root: Path):
        self.root = root.resolve()
        STORE.mkdir(parents=True, exist_ok=True)
        self.path = STORE / (hashlib.sha1(str(self.root).lower().encode()).hexdigest()[:16] + ".json")
        self.lock = threading.Lock()
        self.files: dict[str, dict] = {}  # rel -> {mtime, size, chunks:[{start,end,text,vec}]}
        self.embedding_ok = True
        self._load()
        self._bm25 = None
        self._worker = None

    # ---------------------------------------------------------------- storage
    def _load(self):
        try:
            self.files = json.loads(self.path.read_text("utf-8"))["files"]
        except Exception:  # noqa: BLE001
            self.files = {}

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        with self.lock:
            data = json.dumps({"root": str(self.root), "files": self.files})
        tmp.write_text(data, "utf-8")
        os.replace(tmp, self.path)

    # ---------------------------------------------------------------- scanning
    def _list_files(self) -> list[str]:
        try:  # respect .gitignore when this is a git repo
            r = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=self.root, capture_output=True,
                               text=True, timeout=30)
            if r.returncode == 0 and r.stdout.strip():
                rels = r.stdout.splitlines()
                return [p for p in rels if self._wanted(p)][:MAX_FILES]
        except Exception:  # noqa: BLE001
            pass
        out = []
        for dp, dns, fns in os.walk(self.root):
            dns[:] = [d for d in dns if d not in SKIP_DIRS and not d.startswith(".")]
            for f in fns:
                rel = os.path.relpath(os.path.join(dp, f), self.root).replace("\\", "/")
                if self._wanted(rel):
                    out.append(rel)
                    if len(out) >= MAX_FILES:
                        return out
        return out

    def _wanted(self, rel: str) -> bool:
        parts = rel.replace("\\", "/").split("/")
        if any(p in SKIP_DIRS for p in parts[:-1]) or SKIP_FILES.search(rel):
            return False
        return Path(rel).suffix.lower() in TEXT_EXT

    def refresh(self) -> int:
        """Re-chunks new/changed files (keyword search works at once); embeddings fill in on a background thread."""
        changed = 0
        seen = set()
        for rel in self._list_files():
            p = self.root / rel
            try:
                st = p.stat()
            except OSError:
                continue
            if st.st_size > MAX_FILE_BYTES:
                continue
            seen.add(rel)
            old = self.files.get(rel)
            if old and old["mtime"] == st.st_mtime and old["size"] == st.st_size:
                continue
            try:
                lines = p.read_text("utf-8", errors="replace").splitlines()
            except OSError:
                continue
            chunks = []
            step = CHUNK_LINES - OVERLAP
            for s in range(0, max(len(lines), 1), step):
                body = "\n".join(lines[s:s + CHUNK_LINES])
                if body.strip():
                    chunks.append({"start": s + 1, "end": min(s + CHUNK_LINES, len(lines)), "text": body, "vec": None})
                if s + CHUNK_LINES >= len(lines):
                    break
            with self.lock:
                self.files[rel] = {"mtime": st.st_mtime, "size": st.st_size, "chunks": chunks}
            changed += 1
        with self.lock:
            for rel in [r for r in self.files if r not in seen]:
                del self.files[rel]
                changed += 1
        if changed:
            self._bm25 = None
            self._save()
        self._start_embedding()
        return changed

    def _pending(self):
        with self.lock:
            return [(rel, i) for rel, f in self.files.items() for i, c in enumerate(f["chunks"]) if c["vec"] is None]

    def _start_embedding(self):
        if not self.embedding_ok or (self._worker and self._worker.is_alive()) or not self._pending():
            return
        self._worker = threading.Thread(target=self._embed_all, daemon=True)
        self._worker.start()

    def _embed_all(self):
        pending = self._pending()
        last_save = time.time()
        for b in range(0, len(pending), 32):
            batch = pending[b:b + 32]
            with self.lock:
                texts = [f"search_document: {rel}\n" + self.files[rel]["chunks"][i]["text"][:6000]
                         for rel, i in batch if rel in self.files and i < len(self.files[rel]["chunks"])]
            if len(texts) != len(batch):
                continue  # files changed meanwhile; next refresh picks them up
            vecs = embed(texts)
            if vecs is None:
                self.embedding_ok = False
                return
            with self.lock:
                for (rel, i), v in zip(batch, vecs):
                    if rel in self.files and i < len(self.files[rel]["chunks"]):
                        self.files[rel]["chunks"][i]["vec"] = [round(x, 5) for x in norm(v)]
            if time.time() - last_save > 20:
                self._save()
                last_save = time.time()
        self._save()

    # ---------------------------------------------------------------- search
    def _all_chunks(self):
        with self.lock:
            return [(rel, c) for rel, f in self.files.items() for c in f["chunks"]]

    def search(self, query: str, k: int = 8, path_filter: str = "") -> list[tuple[str, dict, float]]:
        if self._bm25 is None:  # tokenised chunks, rebuilt only when files change
            self._bm25 = [(r, c, Counter(tokens(r + " " + c["text"]))) for r, c in self._all_chunks()]
        rows = self._bm25
        if path_filter:
            pf = path_filter.replace("\\", "/").lower()
            rows = [row for row in rows if pf in row[0].lower()]
        if not rows:
            return []
        items = [(r, c) for r, c, _ in rows]
        # keyword ranking (BM25)
        q = [t for t in tokens(query) if t not in STOP] or tokens(query)
        docs = [d for _, _, d in rows]
        n = len(docs)
        avg = sum(sum(d.values()) for d in docs) / n
        df = Counter(t for d in docs for t in set(q) if t in d)
        bm = []
        for d in docs:
            ln, s = sum(d.values()), 0.0
            for t in set(q):
                if t in d:
                    idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
                    s += idf * d[t] * 2.2 / (d[t] + 1.2 * (0.25 + 0.75 * ln / avg))
            bm.append(s)
        rank_bm = sorted(range(n), key=lambda i: -bm[i])
        # meaning ranking (embeddings), when available
        rank_vec = []
        qv = embed([f"search_query: {query}"]) if self.embedding_ok else None
        if qv:
            qv = norm(qv[0])
            idx = [i for i, (_, c) in enumerate(items) if c["vec"]]
            if idx:
                if np is not None:
                    sims = np.asarray([items[i][1]["vec"] for i in idx], dtype=np.float32) @ np.asarray(qv, dtype=np.float32)
                    sims = sims.tolist()
                else:
                    sims = [sum(a * b for a, b in zip(items[i][1]["vec"], qv)) for i in idx]
                rank_vec = [idx[j] for j in sorted(range(len(idx)), key=lambda j: -sims[j])]
        # reciprocal rank fusion (weights: keyword 1, meaning VEC_WEIGHT); data/doc files count a little less
        score: dict[int, float] = {}
        for rank, w in ((rank_bm[:200], 1.0), (rank_vec[:200], VEC_WEIGHT)):
            for pos, i in enumerate(rank):
                score[i] = score.get(i, 0) + w / (60 + pos)
        for i in range(n):
            if bm[i] == 0 and i not in rank_vec[:200]:  # no keyword hit and no vector: nothing
                score.pop(i, None)
            elif i in score and Path(items[i][0]).suffix.lower() in DATA_EXT:
                score[i] *= DATA_WEIGHT
        best = sorted(score, key=lambda i: -score[i])[:k]
        return [(items[i][0], items[i][1], score[i]) for i in best]

    def status(self) -> dict:
        chunks = self._all_chunks()
        done = sum(1 for _, c in chunks if c["vec"])
        return {"root": str(self.root), "files": len(self.files), "chunks": len(chunks), "embedded": done,
                "embedding": "on" if self.embedding_ok else "off (Ollama unreachable: keyword search only)"}


INDEXES: dict[str, Index] = {}


def get_index(root: str | None) -> Index:
    r = Path(root or os.environ.get("CHEAP_CONTEXT_ROOT") or os.getcwd()).resolve()
    key = str(r).lower()
    if key not in INDEXES:
        INDEXES[key] = Index(r)
    return INDEXES[key]


def trim(text: str, query: str, max_lines: int) -> tuple[str, int]:
    """Keeps the lines around query hits when a chunk is longer than max_lines."""
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return text, 0
    q = set(tokens(query))
    hits = [i for i, l in enumerate(lines) if q & set(tokens(l))] or [0]
    centre = hits[len(hits) // 2]
    s = max(0, min(centre - max_lines // 2, len(lines) - max_lines))
    return "\n".join(lines[s:s + max_lines]), s


def render(root: Path, res, query: str, max_lines: int) -> list[tuple[str, int, int, str]]:
    """Turns ranked chunks into line windows; windows of the same file that overlap or touch are merged,
    so the same lines are never returned twice. Keeps the ranking order of each file's best hit."""
    wins: list[list] = []
    for rel, c, _ in res:
        body, off = trim(c["text"], query, max_lines)
        s = c["start"] + off
        e = s + body.count("\n")
        for w in wins:
            if w[0] == rel and s <= w[2] + 3 and e >= w[1] - 3:
                w[1], w[2] = min(w[1], s), max(w[2], e)
                break
        else:
            wins.append([rel, s, e])
    out = []
    for rel, s, e in wins:
        try:
            lines = (root / rel).read_text("utf-8", errors="replace").splitlines()
        except OSError:
            continue
        out.append((rel, s, e, "\n".join(lines[s - 1:e])))
    return out


# -------------------------------------------------------------------- tools
def tool_search_code(args: dict) -> str:
    query = str(args.get("query", "")).strip()
    if not query:
        return "Give a query, e.g. 'where is the login password hashed'."
    k = max(1, min(int(args.get("k", 6)), 20))
    max_lines = max(10, min(int(args.get("max_lines", 40)), 120))
    idx = get_index(args.get("root"))
    idx.refresh()
    res = idx.search(query, k, str(args.get("path", "")))
    if not res:
        return f"No matches in {idx.root}. Try other words, or use Grep for an exact string."
    out = [f"── {rel}:{s}-{e}\n{body}" for rel, s, e, body in render(idx.root, res, query, max_lines)]
    st = idx.status()
    note = "" if st["embedded"] >= st["chunks"] else f"\n(index still embedding: {st['embedded']}/{st['chunks']} chunks; keyword ranking covers the rest)"
    return "\n\n".join(out) + note + "\n\nBefore editing a file, Read the exact lines you will change."


def tool_index_status(args: dict) -> str:
    idx = get_index(args.get("root"))
    idx.refresh()
    return json.dumps(idx.status(), indent=1)


TOOLS = [
    {"name": "search_code",
     "description": ("Find the code relevant to a question without reading whole files. Hybrid keyword + meaning search "
                     "over the project; returns the best small chunks with file:line ranges. Use this BEFORE reading "
                     "large files; then Read only the exact lines you need."),
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string", "description": "What you are looking for, in words or identifiers"},
         "k": {"type": "integer", "description": "How many chunks (default 6, max 20)"},
         "path": {"type": "string", "description": "Optional: only files whose path contains this text"},
         "max_lines": {"type": "integer", "description": "Lines per chunk (default 40)"},
         "root": {"type": "string", "description": "Project folder (default: the session's folder)"}},
         "required": ["query"]}, "handler": tool_search_code},
    {"name": "index_status",
     "description": "Shows how much of the project the search index covers.",
     "inputSchema": {"type": "object", "properties": {"root": {"type": "string"}}}, "handler": tool_index_status},
]


# -------------------------------------------------------------------- MCP over stdio
def reply(mid, result=None, error=None):
    msg = {"jsonrpc": "2.0", "id": mid}
    msg["error" if error else "result"] = error or result
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


def main():
    sys.stdin.reconfigure(encoding="utf-8")  # Windows defaults to cp1252
    sys.stdout.reconfigure(encoding="utf-8")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        method, mid = msg.get("method"), msg.get("id")
        if mid is None:  # notification
            continue
        try:
            if method == "initialize":
                reply(mid, {"protocolVersion": msg.get("params", {}).get("protocolVersion", "2025-06-18"),
                            "capabilities": {"tools": {}},
                            "serverInfo": {"name": "cheap-context", "version": "1.0.0"}})
            elif method == "ping":
                reply(mid, {})
            elif method == "tools/list":
                reply(mid, {"tools": [{k: v for k, v in t.items() if k != "handler"} for t in TOOLS]})
            elif method == "tools/call":
                p = msg.get("params", {})
                t = next((t for t in TOOLS if t["name"] == p.get("name")), None)
                if not t:
                    reply(mid, error={"code": -32602, "message": f"unknown tool {p.get('name')}"})
                    continue
                try:
                    text, err = t["handler"](p.get("arguments") or {}), False
                except Exception as exc:  # noqa: BLE001
                    text, err = f"{type(exc).__name__}: {exc}", True
                reply(mid, {"content": [{"type": "text", "text": text}], "isError": err})
            else:
                reply(mid, error={"code": -32601, "message": f"method not found: {method}"})
        except Exception as exc:  # noqa: BLE001
            reply(mid, error={"code": -32603, "message": str(exc)})


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--index":  # pre-build: py server.py --index <project folder>
        ix = get_index(sys.argv[2])
        ix.refresh()
        if ix._worker:
            ix._worker.join()
        print(json.dumps(ix.status(), indent=1))
    else:
        main()
