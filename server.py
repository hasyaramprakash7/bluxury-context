"""bluxury-context: a local MCP server that lets an AI coding agent read only the code it needs.

Tools
  repo_map         ranked map of the project's most important files and symbols (PageRank), within a token budget
  outline          names + signatures of everything in a file or folder, no bodies
  find_symbol      exact lookup of a function / class / method by name -> just its lines
  find_references  every real use of one definition (syntax tree + imports, see semantic.py; or a language server)
  call_graph       what a function calls and who calls it, resolved to file:line
  replace_symbol   rewrite a whole function/class by name (syntax-checked)
  insert_code      add code before/after a function/class
  rename_symbol    rename a definition and its real uses across files (preview, then apply)
  search_code      plain-English / keyword search over whole functions (BM25 + local embeddings)
  index_status     what is indexed

Parsing: tree-sitter (tree-sitter-language-pack, 300+ languages, grammars downloaded on first use). Without it:
Python's built-in ast for .py files and fixed line windows for everything else. Embeddings: Ollama
nomic-embed-text when it is running, otherwise keyword search only. MCP over stdio, newline-delimited JSON-RPC.
The index lives in ~/.bluxury-context (or $BLUXURY_CONTEXT_HOME), never inside your project.
"""
from __future__ import annotations

import ast
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

VERSION = "4.4.0"
INDEX_FORMAT = 6
OLLAMA = os.environ.get("BLUXURY_CONTEXT_OLLAMA", "http://127.0.0.1:11434")
EMBED_MODEL = os.environ.get("BLUXURY_CONTEXT_EMBED_MODEL", "nomic-embed-text")
import home  # noqa: E402

STORE = home.store()
WINDOW, OVERLAP, MAX_SYMBOL_CHUNK = 60, 10, 150
MAX_FILE_BYTES, MAX_FILES = 1_000_000, 8000
VEC_WEIGHT = float(os.environ.get("BLUXURY_CONTEXT_VEC_WEIGHT", "0.35"))
ADAPTIVE = os.environ.get("BLUXURY_CONTEXT_ADAPTIVE", "1") != "0"
DATA_WEIGHT = float(os.environ.get("BLUXURY_CONTEXT_DATA_WEIGHT", "0.8"))
SKIP_DIRS = {"node_modules", ".git", "dist", "build", ".venv", "venv", "env", "__pycache__", ".next", ".nuxt",
             ".vite", "coverage", ".mypy_cache", ".pytest_cache", ".ruff_cache", "target", "out", "bin", "obj",
             ".idea", ".vscode", ".gradle", "Pods", "vendor", ".dart_tool", ".terraform"}
BINARY_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".svgz", ".pdf", ".zip", ".gz", ".tar", ".7z",
              ".rar", ".exe", ".dll", ".so", ".dylib", ".a", ".lib", ".o", ".obj", ".class", ".jar", ".pyc", ".pyd",
              ".woff", ".woff2", ".ttf", ".otf", ".eot", ".mp3", ".mp4", ".mov", ".avi", ".wav", ".ogg", ".webm",
              ".db", ".sqlite", ".bin", ".pkl", ".npy", ".npz", ".onnx", ".pt", ".safetensors", ".wasm", ".lock"}
SKIP_FILES = re.compile(r"(package-lock\.json|yarn\.lock|pnpm-lock\.yaml|Cargo\.lock|poetry\.lock|\.min\.(js|css)|\.map)$", re.I)
DATA_EXT = {".json", ".yml", ".yaml", ".toml", ".txt", ".md", ".xml", ".ini", ".cfg", ".csv", ".svg", ".rst"}
STOP = set("a an the is are was were be been of to in on at for by with from and or not it this that these those "
           "how what where when which who why does do did can could should would will i you we they my our your "
           "get gets make makes use used using there here into out up down its it's than then so if".split())
COMMON = set("self this cls true false none null nil undefined function return const let var def class new import "
             "from export default if else for while try catch except raise throw async await static public private "
             "int str string bool void char float double list dict map set len print main init get set value data "
             "id name type key item items result args kwargs props state error err e i j k x y n".split())

sys.path.insert(0, str(Path(__file__).resolve().parent))
import semantic  # noqa: E402  code understanding: which definition a name means

try:  # optional: fast vector maths
    import numpy as np
except Exception:  # noqa: BLE001
    np = None
try:  # optional: tree-sitter for 300+ languages
    import tree_sitter_language_pack as tslp
except Exception:  # noqa: BLE001
    tslp = None


def log(*a):
    print("[bluxury-context]", *a, file=sys.stderr, flush=True)


# ------------------------------------------------------------------ text helpers
def stem(w: str) -> str:
    """Light English stemming so 'campaigns', 'sending', 'limited' match 'campaign', 'send', 'limit'."""
    if len(w) > 5:
        for suf in ("ings", "ing", "ies", "ied", "ers", "ed", "es", "er", "s"):
            if w.endswith(suf) and len(w) - len(suf) >= 4:
                w = w[: -len(suf)] + ("y" if suf in ("ies", "ied") else "")
                break
    elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        w = w[:-1]
    if len(w) > 4 and w.endswith("e"):  # serve / served / serving -> serv
        w = w[:-1]
    return w


def tokens(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]*|\d+", text):
        out.append(stem(w.lower()))
        parts = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+", w)  # camelCase / PascalCase
        if len(parts) > 1:
            out += [stem(p.lower()) for p in parts]
        elif "_" in w:
            out += [stem(p.lower()) for p in w.split("_") if p]
    return out


SPELLING = {"colour": "color", "colours": "colors", "behaviour": "behavior", "initialise": "initialize",
            "initialised": "initialized", "customise": "customize", "optimise": "optimize", "serialise": "serialize",
            "normalise": "normalize", "favourite": "favorite", "centre": "center", "licence": "license",
            "analyse": "analyze", "organise": "organize", "recognise": "recognize", "cancelled": "canceled"}


def query_tokens(q: str) -> list[str]:
    toks = [stem(SPELLING.get(t, t)) for t in tokens(q) if t not in STOP]
    return toks or tokens(q)


def norm(v):
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


class Unreachable(Exception):
    pass


def _embed_call(texts: list[str]) -> list[list[float]]:
    req = urllib.request.Request(f"{OLLAMA}/api/embed", data=json.dumps({"model": EMBED_MODEL, "input": texts,
                                                                         "truncate": True}).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return json.load(r)["embeddings"]
    except urllib.error.HTTPError:
        raise  # Ollama is there but refused this input
    except Exception as exc:  # noqa: BLE001  connection refused, timeout …
        raise Unreachable(exc) from exc


def embed_batch(texts: list[str]) -> list[list[float] | None]:
    """Vectors for texts; a text Ollama refuses gets None instead of failing the whole batch.
    Raises Unreachable when there is no Ollama at all."""
    try:
        return _embed_call(texts)
    except urllib.error.HTTPError as exc:
        if len(texts) > 1:  # split until the bad input is found
            mid = len(texts) // 2
            return embed_batch(texts[:mid]) + embed_batch(texts[mid:])
        if len(texts[0]) > 1500:
            return embed_batch([texts[0][:1500]])
        log("embedding skipped for one chunk:", exc)
        return [None]


def embed(texts: list[str]) -> list[list[float]] | None:
    try:
        vecs = embed_batch(texts)
        return None if any(v is None for v in vecs) else vecs
    except Unreachable as exc:  # no Ollama -> keyword search only
        log("embeddings unavailable:", exc)
        return None


# ------------------------------------------------------------------ parsing
_lang_ok: dict[str, bool] = {}


def ts_language(rel: str) -> str | None:
    if tslp is None:
        return None
    try:
        lang = tslp.detect_language_from_path(rel)
    except Exception:  # noqa: BLE001
        return None
    if not lang:
        return None
    if lang not in _lang_ok:
        try:
            if not tslp.has_language(lang):
                tslp.download([lang])
            tslp.get_parser(lang)
            _lang_ok[lang] = True
        except Exception as exc:  # noqa: BLE001  grammar not available offline: fall back
            log(f"no grammar for {lang}: {exc}")
            _lang_ok[lang] = False
    return lang if _lang_ok[lang] else None


def _kind(k) -> str:
    return str(getattr(k, "name", k)).split(".")[-1].lower()


DEF_NODE = re.compile(r"(function|method|class|struct|interface|enum|trait|impl|module|object|constructor|protocol|"
                      r"record|union|namespace|subroutine|procedure)")
DEF_SUFFIX = re.compile(r"(definition|declaration|item|specifier|signature|_def|^function|^method|^class)$")
NOT_DEF = re.compile(r"(call|invocation|type_identifier|forward|reference|parameter|argument|expression|body|literal|"
                     r"modifier|clause|list|import|access)")
NAME_NODE = re.compile(r"(identifier|name|constant|word)$")


def _node_name(node) -> str:
    """Name of a definition node: the 'name' field, else the declarator chain (C/C++), else first identifier child."""
    n = node.child_by_field_name("name")
    if n is None:
        d = node.child_by_field_name("declarator")
        while d is not None and d.child_by_field_name("declarator") is not None:
            d = d.child_by_field_name("declarator")
        n = d
    if n is not None and not NAME_NODE.search(n.type):
        n = next((c for c in n.children if NAME_NODE.search(c.type)), n)
    if n is None:
        n = next((c for c in node.children if NAME_NODE.search(c.type)), None)
    if n is None:
        return ""
    txt = n.text.decode("utf-8", "replace") if isinstance(n.text, (bytes, bytearray)) else str(n.text)
    txt = txt.split("(")[0].strip()
    return txt.split("::")[-1] if len(txt) <= 80 and "\n" not in txt else ""


def generic_symbols(lang: str, text: str) -> list[dict]:
    """Language-agnostic: walk the syntax tree and keep every node that looks like a definition."""
    try:
        tree = tslp.get_parser(lang).parse(text.encode("utf-8"))
    except Exception:  # noqa: BLE001
        return []
    lines, out = text.splitlines(), []
    stack = [(tree.root_node, "")]
    while stack:
        node, parent = stack.pop()
        t = node.type
        qual_parent = parent
        if DEF_NODE.search(t) and DEF_SUFFIX.search(t) and not NOT_DEF.search(t):
            name = _node_name(node)
            if name:
                kind = "class" if re.search(r"class|struct|interface|trait|impl|object|enum|record|protocol|union|module|namespace", t) \
                    else ("method" if parent else "function")
                qual = f"{parent}.{name}" if parent else name
                start, end = node.start_point[0] + 1, node.end_point[0] + 1
                out.append({"name": name, "qual": qual, "kind": kind, "sig": lines[start - 1].strip()[:300] if start <= len(lines) else "",
                            "start": start, "end": end, "doc": ""})
                qual_parent = qual if kind == "class" else parent
        for c in reversed(node.children):
            stack.append((c, qual_parent))
    return out


def merge_symbols(primary: list[dict], extra: list[dict]) -> list[dict]:
    """Adds symbols the language pack's structure missed (same name within a line of each other = same symbol)."""
    seen = {(s["name"], s["start"]) for s in primary}
    near = {(s["name"], s["start"] + d) for s in primary for d in (-1, 1)}
    merged = primary + [s for s in extra if (s["name"], s["start"]) not in seen and (s["name"], s["start"]) not in near]
    merged.sort(key=lambda s: (s["start"], -s["end"]))
    return merged


CONTAINER_KINDS = {"class", "interface", "struct", "enum", "module", "namespace", "trait", "impl"}
SCRIPT_HOSTS = {".vue", ".svelte", ".astro", ".html", ".htm", ".php"}
SCRIPT_TAG = re.compile(r"<script\b([^>]*)>(.*?)</script>", re.S | re.I)


def script_blocks(rel: str, text: str) -> list[dict]:
    """Functions inside <script> blocks of Vue / Svelte / Astro / HTML files, with the file's real line numbers."""
    if tslp is None or Path(rel).suffix.lower() not in SCRIPT_HOSTS:
        return []
    out = []
    for m in SCRIPT_TAG.finditer(text):
        attrs, body = m.group(1), m.group(2)
        if re.search(r"\bsrc\s*=", attrs) or not body.strip():
            continue
        lang = "typescript" if re.search(r"lang\s*=\s*[\"']ts", attrs) else "javascript"
        if not ts_language("x." + ("ts" if lang == "typescript" else "js")):
            continue
        offset = text.count("\n", 0, m.start(2))  # lines before the script body
        for s in generic_symbols(lang, body):
            s = dict(s, start=s["start"] + offset, end=s["end"] + offset)
            out.append(s)
    return out


_JS = r"^(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=\n]+)?=(?!=)"
CONST_RULES = {  # top-level constants/variables, by file type: config objects, tables, flags people look up by name
    (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts"): _JS,
    (".py", ".pyi"): r"^([A-Za-z_]\w*)\s*(?::[^=\n]+)?=(?!=)",
    (".go",): r"^(?:const|var)\s+([A-Za-z_]\w*)",
    (".rs",): r"^(?:pub(?:\([\w:]+\))?\s+)?(?:const|static)\s+(?:mut\s+)?([A-Za-z_]\w*)",
    (".rb",): r"^([A-Z]\w*)\s*=(?!=)",
    (".php",): r"^(?:const\s+([A-Za-z_]\w*)|define\(\s*['\"](\w+))",
    (".c", ".h", ".cpp", ".hpp", ".cc", ".cxx"): r"^#define\s+([A-Za-z_]\w*)",
    (".swift", ".kt", ".kts", ".scala", ".dart"): r"^(?:public\s+|private\s+|internal\s+)?(?:let|val|var|const|final)\s+([A-Za-z_]\w*)",
}
OPEN, CLOSE = "([{", ")]}"


def _statement_end(lines: list[str], i: int, cap: int = 80) -> int:
    """0-based last line of the statement that starts on line i (bracket balance, roughly; strings not parsed)."""
    depth = 0
    for j in range(i, min(len(lines), i + cap)):
        line = re.sub(r"(['\"`]).*?\1", "", lines[j])
        depth += sum(line.count(c) for c in OPEN) - sum(line.count(c) for c in CLOSE)
        if depth <= 0 and not re.search(r"[=,+\-*/\\(\[{]\s*$", line.rstrip()):
            return j
    return i


def top_constants(rel: str, text: str) -> list[dict]:
    ext = Path(rel).suffix.lower()
    rule = next((r for exts, r in CONST_RULES.items() if ext in exts), None)
    if not rule:
        return []
    pat, lines, out = re.compile(rule), text.splitlines(), []
    i = 0
    while i < len(lines):
        m = pat.match(lines[i])
        if not m or lines[i].startswith(("if __name__", "    ", "\t")):
            i += 1
            continue
        name = next(g for g in m.groups() if g)
        end = _statement_end(lines, i)
        a = lead_comment(lines, i + 1)
        doc = " ".join(re.sub(r"^\s*(//+|#+|/\*+|\*+/?|--)\s?", "", lines[k]).strip() for k in range(a - 1, i))
        out.append({"name": name, "qual": name, "kind": "constant", "sig": lines[i].strip()[:300],
                    "start": i + 1, "end": end + 1, "doc": doc[:200]})
        i = end + 1
    return out


def parse_symbols(rel: str, text: str) -> tuple[list[dict], str]:
    """Returns ([{name, qual, kind, sig, start, end, doc}], parser) with 1-based inclusive lines."""
    embedded = script_blocks(rel, text)
    syms, parser = _parse_symbols(rel, text)
    syms = merge_symbols(syms, embedded) if embedded else syms
    consts = top_constants(rel, text)
    if consts:  # functions defined as `const f = () => …` are already symbols: keep those, add only the rest
        taken = {(s["name"], s["start"] + d) for s in syms for d in (-1, 0, 1)}
        syms = merge_symbols(syms, [c for c in consts if (c["name"], c["start"]) not in taken])
    return syms, parser


def _parse_symbols(rel: str, text: str) -> tuple[list[dict], str]:
    lang = ts_language(rel)
    if lang:
        try:
            res = tslp.process(text, tslp.ProcessConfig(lang))
            out: list[dict] = []

            def walk(items, parent=""):
                for it in items or []:
                    name = it.name or ""
                    if not name:
                        walk(getattr(it, "children", None), parent)
                        continue
                    qual = f"{parent}.{name}" if parent else name
                    sp = it.span
                    sig = (it.signature or "").strip().split("\n")[0][:300]
                    out.append({"name": name, "qual": qual, "kind": _kind(it.kind), "sig": sig,
                                "start": sp.start_line + 1, "end": sp.end_line + 1,
                                "doc": (it.doc_comment or "").strip().split("\n")[0][:200]})
                    walk(getattr(it, "children", None), qual)

            walk(res.structure)
            return merge_symbols(out, generic_symbols(lang, text)), f"tree-sitter:{lang}"
        except Exception as exc:  # noqa: BLE001
            log(f"parse failed for {rel}: {exc}")
    if rel.endswith(".py"):
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return [], "none"
        lines = text.splitlines()
        out = []

        def visit(node, parent=""):
            for n in getattr(node, "body", []):
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    qual = f"{parent}.{n.name}" if parent else n.name
                    start = min([d.lineno for d in n.decorator_list] + [n.lineno])
                    out.append({"name": n.name, "qual": qual, "kind": "class" if isinstance(n, ast.ClassDef) else
                                ("method" if parent else "function"), "sig": lines[n.lineno - 1].strip()[:300],
                                "start": start, "end": n.end_lineno or n.lineno,
                                "doc": (ast.get_docstring(n) or "").split("\n")[0][:200]})
                    visit(n, qual)

        visit(tree)
        return out, "python-ast"
    return [], "none"


COMMENT = re.compile(r"^\s*(//|#|/\*|\*|--|;|'''|\"\"\"|@|\[|<!--|%)")


def lead_comment(lines: list[str], start: int) -> int:
    """First line of the comment/decorator block directly above line `start` (1-based), or `start`."""
    a = start
    while a > 1 and a - 2 < len(lines) and lines[a - 2].strip() and COMMENT.match(lines[a - 2]):
        a -= 1
    return a


def make_chunks(symbols: list[dict], n_lines: int, lines: list[str] | None = None) -> list[dict]:
    """One chunk per function/method (whole, with its doc comment), classes without methods whole, big symbols
    split into windows, and the lines no symbol covers (module-level code) in windows."""
    chunks, covered = [], [False] * (n_lines + 2)
    leaves = []
    for s in symbols:
        has_child = any(o is not s and o["start"] >= s["start"] and o["end"] <= s["end"] and o["qual"].startswith(s["qual"] + ".")
                        for o in symbols)
        if not has_child:
            leaves.append(s)
    for s in leaves:
        a, b = max(1, s["start"]), min(n_lines, s["end"])
        if lines:
            a = lead_comment(lines, a)
            while a < s["start"] and covered[a]:  # never steal lines another symbol already owns
                a += 1
        if b < a:
            continue
        for ln in range(a, b + 1):
            covered[ln] = True
        if b - a + 1 <= MAX_SYMBOL_CHUNK:
            chunks.append({"start": a, "end": b, "sym": s["qual"], "sig": s["sig"]})
        else:
            for w in range(a, b + 1, WINDOW - OVERLAP):
                chunks.append({"start": w, "end": min(b, w + WINDOW - 1), "sym": s["qual"], "sig": s["sig"]})
                if w + WINDOW - 1 >= b:
                    break
    # uncovered gaps (imports, top-level code, class headers, files without symbols)
    ln = 1
    while ln <= n_lines:
        if covered[ln]:
            ln += 1
            continue
        g = ln
        while ln <= n_lines and not covered[ln]:
            ln += 1
        gap_end = ln - 1
        for w in range(g, gap_end + 1, WINDOW - OVERLAP):
            chunks.append({"start": w, "end": min(gap_end, w + WINDOW - 1), "sym": "", "sig": ""})
            if w + WINDOW - 1 >= gap_end:
                break
    chunks.sort(key=lambda c: c["start"])
    return chunks


# ------------------------------------------------------------------ index
class Index:
    def __init__(self, root: Path):
        self.root = root.resolve()
        STORE.mkdir(parents=True, exist_ok=True)
        self.path = STORE / (hashlib.sha1(str(self.root).lower().encode()).hexdigest()[:16] + ".v2.json")
        self.lock = threading.RLock()
        self.files: dict[str, dict] = {}
        self.embedding_ok = True
        self._bm25 = None
        self._worker = None
        self._rank = None
        self.model = semantic.Model(self, self._sem_lang, lambda rel: (self.root / rel).read_bytes())
        try:
            d = json.loads(self.path.read_text("utf-8"))
            if d.get("format") == INDEX_FORMAT:
                self.files = d["files"]
        except Exception:  # noqa: BLE001
            pass

    def _save(self):
        with self.lock:
            data = json.dumps({"format": INDEX_FORMAT, "root": str(self.root), "files": self.files}, separators=(",", ":"))
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(data, "utf-8")
        os.replace(tmp, self.path)

    def _wanted(self, rel: str) -> bool:
        parts = rel.replace("\\", "/").split("/")
        if any(p in SKIP_DIRS for p in parts[:-1]) or SKIP_FILES.search(rel):
            return False
        return Path(rel).suffix.lower() not in BINARY_EXT

    def _list_files(self) -> list[str]:
        ignore = self._ignore_patterns()
        try:  # respects .gitignore in git repos
            r = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=self.root, capture_output=True,
                               text=True, timeout=30, encoding="utf-8", errors="replace")
            if r.returncode == 0 and r.stdout.strip():
                return [p for p in r.stdout.splitlines() if self._wanted(p) and not self._ignored(p, ignore)][:MAX_FILES]
        except Exception:  # noqa: BLE001
            pass
        out = []
        for dp, dns, fns in os.walk(self.root):
            dns[:] = [d for d in dns if d not in SKIP_DIRS and not d.startswith(".")]
            for f in fns:
                rel = os.path.relpath(os.path.join(dp, f), self.root).replace("\\", "/")
                if self._wanted(rel) and not self._ignored(rel, ignore):
                    out.append(rel)
                    if len(out) >= MAX_FILES:
                        return out
        return out

    def _ignore_patterns(self) -> list[re.Pattern]:
        """.bluxuryignore: one glob per line (e.g. templates/catalog/** or *.generated.ts)."""
        pats = []
        f = self.root / ".bluxuryignore"
        if not f.exists():
            f = self.root / ".luxuryignore"  # the name before the rename
        if f.exists():
            for line in f.read_text("utf-8", errors="replace").splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    rx = re.escape(line.rstrip("/")).replace(r"\*\*", ".*").replace(r"\*", "[^/]*").replace(r"\?", ".")
                    pats.append(re.compile(f"^{rx}(/.*)?$"))
        return pats

    @staticmethod
    def _ignored(rel: str, pats) -> bool:
        return any(p.match(rel) for p in pats)

    def refresh(self) -> int:
        changed, seen = 0, set()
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
                raw = p.read_bytes()
            except OSError:
                continue
            if b"\0" in raw[:4000]:
                continue  # binary
            text = raw.decode("utf-8", errors="replace")
            lines = text.splitlines()
            symbols, parser = parse_symbols(rel, text)
            chunks = make_chunks(symbols, len(lines), lines)
            for c in chunks:
                c["vec"] = None
            idents = sorted({w for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", text) if w.lower() not in COMMON})
            with self.lock:
                self.files[rel] = {"mtime": st.st_mtime, "size": st.st_size, "parser": parser, "lines": len(lines),
                                   "symbols": symbols, "chunks": chunks, "idents": idents}
            changed += 1
        with self.lock:
            for rel in [r for r in self.files if r not in seen]:
                del self.files[rel]
                changed += 1
        if changed:
            self._bm25 = None
            self._rank = None
            self._save()
        self._start_embedding()
        return changed

    # ---------------------------------------------------------------- text of a chunk
    def chunk_text(self, rel: str, c: dict, cache: dict | None = None) -> str:
        lines = cache.get(rel) if cache is not None else None
        if lines is None:
            try:
                lines = (self.root / rel).read_text("utf-8", errors="replace").splitlines()
            except OSError:
                lines = []
            if cache is not None:
                cache[rel] = lines
        return "\n".join(lines[c["start"] - 1:c["end"]])

    # ---------------------------------------------------------------- embeddings (background)
    def _pending(self):
        with self.lock:
            return [(rel, i) for rel, f in self.files.items() for i, c in enumerate(f["chunks"])
                    if c["vec"] is None and not c.get("vec_skip")]

    def _start_embedding(self):
        if not self.embedding_ok or (self._worker and self._worker.is_alive()) or not self._pending():
            return
        self._worker = threading.Thread(target=self._embed_all, daemon=True)
        self._worker.start()

    def _embed_all(self):
        pending, cache, last = self._pending(), {}, time.time()
        for b in range(0, len(pending), 32):
            batch = pending[b:b + 32]
            with self.lock:
                ok = all(rel in self.files and i < len(self.files[rel]["chunks"]) for rel, i in batch)
                items = [(rel, self.files[rel]["chunks"][i]) for rel, i in batch] if ok else []
            if not ok:
                continue
            texts = [f"search_document: {rel}\n{c['sig'] or c['sym']}\n" + self.chunk_text(rel, c, cache)[:6000]
                     for rel, c in items]
            try:
                vecs = embed_batch(texts)
            except Unreachable as exc:
                log("embeddings unavailable:", exc)
                self.embedding_ok = False
                return
            with self.lock:
                for (rel, c), v in zip(items, vecs):
                    if v is None:
                        c["vec_skip"] = True  # refused by the model: keyword search still finds it
                    else:
                        c["vec"] = [round(x, 4) for x in norm(v)]
            if time.time() - last > 20:
                self._save()
                last = time.time()
            if len(cache) > 400:
                cache.clear()
        self._save()

    # ---------------------------------------------------------------- symbol lookups
    def all_symbols(self):
        with self.lock:
            return [(rel, s) for rel, f in self.files.items() for s in f["symbols"]]

    def find_symbol(self, name: str, path: str = "") -> list[tuple[str, dict]]:
        syms = [(r, s) for r, s in self.all_symbols() if not path or path.lower() in r.lower()]
        for test in (lambda s: s["qual"] == name or s["name"] == name,
                     lambda s: s["qual"].lower() == name.lower() or s["name"].lower() == name.lower(),
                     lambda s: s["qual"].lower().endswith("." + name.lower()),
                     lambda s: name.lower() in s["qual"].lower()):
            hits = [(r, s) for r, s in syms if test(s)]
            if hits:
                return hits
        return []

    @staticmethod
    def _sem_lang(rel: str) -> str | None:
        if Path(rel).suffix.lower() in SCRIPT_HOSTS or Path(rel).suffix.lower() in DATA_EXT:
            return None
        return ts_language(rel)

    def definitions(self, name: str, path: str = "") -> list[tuple[str, dict]]:
        """Exact definitions only (no fuzzy matching): `name` or `Class.method`."""
        syms = [(r, s) for r, s in self.all_symbols() if not path or path.lower() in r.lower()]
        hits = [(r, s) for r, s in syms if s["qual"] == name or ("." not in name and s["name"] == name)]
        if not hits and "." in name:
            hits = [(r, s) for r, s in syms if s["qual"].endswith("." + name)]
        return hits

    def candidates(self, names: set[str]) -> list[str]:
        """Files that may mention one of the names (index words, or a byte scan for short/common words)."""
        with self.lock:
            files = list(self.files.items())
        out = []
        for rel, f in files:
            if any(n in f["idents"] for n in names):
                out.append(rel)
            elif any(len(n) < 3 or n.lower() in COMMON for n in names):
                try:
                    data = (self.root / rel).read_bytes()
                except OSError:
                    continue
                if any(n.encode() in data for n in names):
                    out.append(rel)
        return out

    def sem_references(self, rel: str, sym: dict, limit: int = 300) -> list[dict]:
        cands = self.candidates({sym["name"]})
        parsed = [c for c in cands if self._sem_lang(c) or c.endswith(".py")]
        all_defs = self.definitions(sym["name"])
        refs = self.model.references(rel, sym, parsed, all_defs, limit)
        # files no parser understands (templates, SQL, docs…): plain text matches, marked as such
        rx = re.compile(rf"(?<![A-Za-z0-9_$]){re.escape(sym['name'])}(?![A-Za-z0-9_$])")
        for c in [c for c in cands if c not in parsed and Path(c).suffix.lower() not in DATA_EXT]:
            for i, line in enumerate(read_lines(self.root, c), 1):
                if rx.search(line):
                    refs.append({"file": c, "line": i, "role": "text", "conf": "text", "in": "", "name": sym["name"]})
        return refs

    def references(self, name: str, path: str = "", limit: int = 60) -> list[tuple[str, int, str, str]]:
        rx = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])")
        with self.lock:
            cands = [rel for rel, f in self.files.items() if name in f["idents"] and (not path or path.lower() in rel.lower())]
        out = []
        for rel in cands:
            try:
                lines = (self.root / rel).read_text("utf-8", errors="replace").splitlines()
            except OSError:
                continue
            syms = self.files[rel]["symbols"]
            for i, line in enumerate(lines, 1):
                if rx.search(line):
                    defs = [s for s in syms if s["start"] == i and s["name"] == name]
                    if defs:
                        continue  # the definition itself
                    enc = [s for s in syms if s["start"] <= i <= s["end"]]
                    enc_name = min(enc, key=lambda s: s["end"] - s["start"])["qual"] if enc else ""
                    out.append((rel, i, enc_name, line.strip()[:200]))
                    if len(out) >= limit:
                        return out
        return out

    # ---------------------------------------------------------------- repo map (PageRank)
    def ranks(self) -> dict[str, float]:
        if self._rank is not None:
            return self._rank
        with self.lock:
            defs = defaultdict(set)
            for rel, f in self.files.items():
                for s in f["symbols"]:
                    if len(s["name"]) > 2 and s["name"].lower() not in COMMON:
                        defs[s["name"]].add(rel)
            files = list(self.files)
            edges = defaultdict(float)
            for rel in files:
                for w in self.files[rel]["idents"]:
                    owners = defs.get(w)
                    if owners and len(owners) <= 5:
                        for o in owners:
                            if o != rel:
                                edges[(rel, o)] += 1 / len(owners)
        out_w = defaultdict(float)
        for (a, _), w in edges.items():
            out_w[a] += w
        n = len(files) or 1
        pr = {f: 1 / n for f in files}
        for _ in range(30):
            nxt = {f: 0.15 / n for f in files}
            for (a, b), w in edges.items():
                nxt[b] += 0.85 * pr[a] * w / out_w[a]
            dangling = sum(pr[f] for f in files if out_w[f] == 0)
            for f in files:
                nxt[f] += 0.85 * dangling / n
            pr = nxt
        self._rank = pr
        return pr

    # ---------------------------------------------------------------- search
    def _rows(self):
        if self._bm25 is None:
            cache, rows = {}, []
            with self.lock:
                items = [(rel, c) for rel, f in self.files.items() for c in f["chunks"]]
            for rel, c in items:
                rows.append((rel, c, Counter(tokens(rel + " " + c["sym"] + " " + c["sig"] + " " + self.chunk_text(rel, c, cache)))))
                if len(cache) > 300:
                    cache.clear()
            self._bm25 = rows
        return self._bm25

    def search(self, query: str, k: int = 6, path_filter: str = ""):
        rows = self._rows()
        if path_filter:
            pf = path_filter.replace("\\", "/").lower()
            rows = [r for r in rows if pf in r[0].lower()]
        if not rows:
            return []
        q = query_tokens(query)
        n = len(rows)
        avg = sum(sum(d.values()) for _, _, d in rows) / n
        df = Counter(t for _, _, d in rows for t in set(q) if t in d)
        idf = {t: math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5)) for t in set(q)}
        total_idf = sum(idf.values()) or 1.0
        bm, cov = [], []
        for _, c, d in rows:
            ln, s, covered = sum(d.values()), 0.0, 0.0
            name = set(tokens(c["sym"]))
            for t in set(q):
                if t in d:
                    s += idf[t] * d[t] * 2.2 / (d[t] + 1.2 * (0.25 + 0.75 * ln / avg))
                    covered += idf[t]
                    if t in name:  # the name of the function itself matches
                        s += idf[t]
            # chunks that contain more of the question's distinct (rare) words beat ones repeating one word
            bm.append(s * (0.4 + 0.6 * covered / total_idf) ** 2)
            cov.append(covered / total_idf)
        rank_bm = sorted(range(n), key=lambda i: -bm[i])
        # adaptive fusion: when the best keyword hit already holds (nearly) all the question's rare words, trust
        # keywords; when the question's words barely occur in the code, lean on meaning search instead
        top_cov = cov[rank_bm[0]] if bm[rank_bm[0]] > 0 else 0.0
        vec_w = VEC_WEIGHT * (max(0.3, 2.0 - 1.7 * top_cov) if ADAPTIVE else 1.0)
        rank_vec = []
        qv = embed([f"search_query: {query}"]) if self.embedding_ok else None
        if qv:
            qv = norm(qv[0])
            idx = [i for i, (_, c, _) in enumerate(rows) if c.get("vec")]
            if idx:
                if np is not None:
                    sims = (np.asarray([rows[i][1]["vec"] for i in idx], dtype=np.float32) @ np.asarray(qv, dtype=np.float32)).tolist()
                else:
                    sims = [sum(a * b for a, b in zip(rows[i][1]["vec"], qv)) for i in idx]
                rank_vec = [idx[j] for j in sorted(range(len(idx)), key=lambda j: -sims[j])]
        score: dict[int, float] = {}
        for rank, w in ((rank_bm[:200], 1.0), (rank_vec[:200], vec_w)):
            for pos, i in enumerate(rank):
                score[i] = score.get(i, 0) + w / (60 + pos)
        top_vec = set(rank_vec[:200])
        for i in list(score):
            if bm[i] == 0 and i not in top_vec:
                score.pop(i)
            elif Path(rows[i][0]).suffix.lower() in DATA_EXT:
                score[i] *= DATA_WEIGHT
        best = sorted(score, key=lambda i: -score[i])[:k]
        return [(rows[i][0], rows[i][1], score[i]) for i in best]

    def status(self) -> dict:
        with self.lock:
            chunks = [c for f in self.files.values() for c in f["chunks"]]
            parsers = Counter(f["parser"].split(":")[0] for f in self.files.values())
            langs = Counter(f["parser"].split(":")[1] for f in self.files.values() if ":" in f["parser"])
            syms = sum(len(f["symbols"]) for f in self.files.values())
        return {"root": str(self.root), "files": len(self.files), "symbols": syms, "chunks": len(chunks),
                "embedded": sum(1 for c in chunks if c.get("vec")), "embed_skipped": sum(1 for c in chunks if c.get("vec_skip")), "parsers": dict(parsers),
                "languages": dict(langs.most_common(15)),
                "embedding": "on" if self.embedding_ok else "off (Ollama unreachable: keyword search only)",
                "tree_sitter": "on" if tslp else "off (pip install tree-sitter-language-pack for 300+ languages)"}


INDEXES: dict[str, Index] = {}


def get_index(root: str | None) -> Index:
    r = Path(root or os.environ.get("BLUXURY_CONTEXT_ROOT") or os.getcwd()).resolve()
    key = str(r).lower()
    if key not in INDEXES:
        INDEXES[key] = Index(r)
    return INDEXES[key]


def label(s: dict) -> str:
    """Signature with the name always visible (arrow functions' signatures don't contain it)."""
    sig = s["sig"] or ""
    if not sig:
        return f"{s['kind']} {s['name']}"
    return sig if s["name"] in sig else f"{s['name']} = {sig}"


def read_lines(root: Path, rel: str) -> list[str]:
    try:
        return (root / rel).read_text("utf-8", errors="replace").splitlines()
    except OSError:
        return []


def focus(lines: list[str], start: int, end: int, query: str, max_lines: int) -> tuple[int, int]:
    """Narrows [start, end] to max_lines around the lines that match the query best."""
    if end - start + 1 <= max_lines:
        return start, end
    q = set(query_tokens(query))
    hits = [i for i in range(start, end + 1) if q & set(tokens(lines[i - 1] if i - 1 < len(lines) else ""))] or [start]
    centre = hits[len(hits) // 2]
    s = max(start, min(centre - max_lines // 2, end - max_lines + 1))
    return s, s + max_lines - 1


def render(idx: Index, res, query: str, max_lines: int) -> list[tuple[str, int, int, str, str]]:
    """Ranked chunks -> line windows (merged when they overlap) -> (file, start, end, symbol, text)."""
    wins: list[list] = []
    cache: dict[str, list[str]] = {}
    for rel, c, _ in res:
        lines = cache.setdefault(rel, read_lines(idx.root, rel))
        s, e = focus(lines, c["start"], c["end"], query, max_lines)
        for w in wins:
            if w[0] == rel and s <= w[2] + 3 and e >= w[1] - 3:
                w[1], w[2] = min(w[1], s), max(w[2], e)
                break
        else:
            wins.append([rel, s, e, c["sym"]])
    out = []
    for rel, s, e, sym in wins:
        body = "\n".join(cache[rel][s - 1:e])
        if sym:  # always show the function's own first line (its name/signature), even when the window is further in
            first = next((c["start"] for r, c, _ in res if r == rel and c["sym"] == sym), s)
            if first < s:
                body = cache[rel][first - 1] + f"\n    … ({s - first - 1} lines) …\n" + body
                s = first
        out.append((rel, s, e, sym, body))
    return out


# ------------------------------------------------------------------ tools
def _i(args, key, default, lo, hi):
    try:
        return max(lo, min(int(args.get(key, default)), hi))
    except (TypeError, ValueError):
        return default


def tool_search_code(args: dict) -> str:
    query = str(args.get("query", "")).strip()
    if not query:
        return "Give a query, e.g. 'where is the password hashed'."
    idx = get_index(args.get("root"))
    idx.refresh()
    res = idx.search(query, _i(args, "k", 6, 1, 20), str(args.get("path", "")))
    if not res:
        return f"No matches in {idx.root}. Try other words, find_symbol for a name, or Grep for an exact string."
    out = [f"── {rel}:{s}-{e}" + (f"  [{sym}]" if sym else "") + f"\n{body}"
           for rel, s, e, sym, body in render(idx, res, query, _i(args, "max_lines", 40, 10, 150))]
    st = idx.status()
    note = "" if st["embedded"] + st["embed_skipped"] >= st["chunks"] else f"\n(meaning index still building: {st['embedded']}/{st['chunks']})"
    return "\n\n".join(out) + note


def tool_find_symbol(args: dict) -> str:
    names = several(args, "name")
    if len(names) > 1:
        return "\n\n".join(tool_find_symbol({**args, "name": n}) for n in names)
    name = names[0] if names else ""
    if not name:
        return "Give a symbol name, e.g. 'createUser' or 'Cart.total'."
    idx = get_index(args.get("root"))
    idx.refresh()
    hits = idx.find_symbol(name, str(args.get("path", "")))
    if not hits:
        return f"No symbol named {name!r}. Try search_code or find_references."
    body = args.get("include_body", True) not in (False, "false", 0)
    max_lines = _i(args, "max_lines", 200, 5, 1000)
    out = []
    for rel, s in hits[:_i(args, "limit", 5, 1, 30)]:
        head = f"── {rel}:{s['start']}-{s['end']}  {s['kind']} {s['qual']}"
        if not body:
            out.append(f"{head}\n{label(s)}")
            continue
        lines = read_lines(idx.root, rel)
        end = min(s["end"], s["start"] + max_lines - 1)
        cut = f"\n… ({s['end'] - end} more lines: Read {rel} from line {end + 1})" if end < s["end"] else ""
        out.append(f"{head}\n" + "\n".join(lines[s["start"] - 1:end]) + cut)
    more = f"\n\n({len(hits) - len(out)} more matches; add path= to narrow)" if len(hits) > len(out) else ""
    return "\n\n".join(out) + more


def _pick(idx, args) -> tuple[list[tuple[str, dict]], str]:
    name = str(args.get("name", "")).strip()
    path = str(args.get("path", "")).replace("\\", "/")
    defs = idx.definitions(name, path)
    line = args.get("line")
    if line and defs:
        try:
            ln = int(line)
            near = [(r, s) for r, s in defs if s["start"] <= ln <= s["end"]]
            defs = near or defs
        except (TypeError, ValueError):
            pass
    return defs, name


def tool_find_references(args: dict) -> str:
    name = str(args.get("name", "")).strip()
    if not name:
        return "Give a name to look up."
    idx = get_index(args.get("root"))
    idx.refresh()
    defs, _ = _pick(idx, args)
    limit = _i(args, "limit", 60, 1, 300)
    want_possible = args.get("include_possible", False) not in (False, "false", 0)
    if str(args.get("engine", "")).lower() == "lsp" and defs:
        import lsp
        res = lsp.references(idx.root, defs[0][0], defs[0][1], idx.candidates({defs[0][1]["name"]}))
        if isinstance(res, str):
            return res
        by_file = defaultdict(list)
        cache = {}
        for rel, ln in res[:limit]:
            enc = idx.model.enclosing(rel, ln)
            lines = cache.setdefault(rel, read_lines(idx.root, rel))
            text = lines[ln - 1].strip()[:160] if ln <= len(lines) else ""
            by_file[rel].append(f"  {ln}: {text}" + (f"   ← in {enc['qual']}" if enc else ""))
        return f"{len(res)} references (language server)\n" + "\n".join(f"{r}\n" + "\n".join(v) for r, v in by_file.items())
    if defs:
        blocks = []
        for rel, sym in defs[:4]:
            refs = idx.sem_references(rel, sym, 400)
            n = Counter(r["conf"] for r in refs)
            seen_lines = set()
            refs = [r for r in refs if (r["file"], r["line"]) not in seen_lines and not seen_lines.add((r["file"], r["line"]))]
            n = Counter(r["conf"] for r in refs)
            shown = [r for r in refs if r["conf"] in ("exact", "likely", "text") or want_possible]
            kind = "method" if "." in sym["qual"] and sym["kind"] == "function" else sym["kind"]
            head = f"{sym['qual']} — {rel}:{sym['start']} ({kind}): {n['exact']} exact" + \
                (f", {n['likely']} likely" if n["likely"] else "") + \
                (f", {n['possible']} possible{' (include_possible=true to list)' if not want_possible else ''}"
                 if n["possible"] else "")
            by_file = defaultdict(list)
            cache = {}
            for r in shown[:limit]:
                lines = cache.setdefault(r["file"], read_lines(idx.root, r["file"]))
                text = lines[r["line"] - 1].strip()[:160] if r["line"] <= len(lines) else ""
                tag = r["role"] + ("" if r["conf"] == "exact" else f", {r['conf']}")
                by_file[r["file"]].append(f"  {r['line']} {tag}: {text}" + (f"   ← in {r['in']}" if r["in"] else ""))
            body = "\n".join(f"{f}\n" + "\n".join(v) for f, v in by_file.items())
            more = f"\n(limit reached: {limit} shown of {len(shown)})" if len(shown) > limit else ""
            blocks.append(head + ("\n" + body if body else "") + more)
        extra = f"\n\n({len(defs) - 4} more definitions named {name!r}; add path= to choose)" if len(defs) > 4 else ""
        return "\n\n".join(blocks) + extra
    refs = idx.references(name, str(args.get("path", "")), limit)
    if not refs:
        return f"No uses of {name!r} found (outside its definition)."
    by_file = defaultdict(list)
    for rel, line, enc, text in refs:
        by_file[rel].append(f"  {line}: {text}" + (f"   ← in {enc}" if enc else ""))
    return f"{name!r} is not defined in this project; text matches:\n" + \
        "\n".join(f"{rel}\n" + "\n".join(v) for rel, v in by_file.items()) + \
        (f"\n(limit reached: {len(refs)} shown)" if len(refs) >= _i(args, "limit", 60, 1, 300) else "")


def outline_rows(symbols: list[dict], docs: bool = False) -> list[str]:
    """One line per symbol: indentation, line range, signature. Also used by the hooks (guide.py)."""
    kinds = {s["qual"]: s["kind"] for s in symbols}
    out, hidden = [], 0
    for s in symbols:
        depth = s["qual"].count(".")
        parent = kinds.get(s["qual"].rsplit(".", 1)[0], "") if depth else ""
        if depth and parent not in CONTAINER_KINDS and s["end"] - s["start"] < 3 and not s["doc"]:
            hidden += 1  # tiny undocumented helpers inside a function: noise in an overview
            continue
        text = re.sub(r"^(export\s+(default\s+)?)?(pub(\(\w+\))?\s+)?(function\*?|def|func|fn|fun|sub)\s+", "", label(s))
        if not re.search(rf"\b{re.escape(s['kind'])}\b", text, re.I) and s["kind"] in CONTAINER_KINDS:
            text = f"{s['kind']} {text}"
        if s["kind"] == "constant":  # NAME = start of value; keyword and trailing comment add nothing here
            text = re.sub(r"^(export\s+)?(const|let|var|static|final|pub)\s+", "", text)
            text = re.sub(r"\s+(//|#).*$", "", text)
        cap = 50 if s["kind"] == "constant" else 100
        text = text if len(text) <= cap else text[:cap - 1] + "…"
        rng = f"{s['start']}" if s["end"] == s["start"] else f"{s['start']}-{s['end']}"
        doc = f"  — {s['doc'][:80]}" if docs and s["doc"] else ""
        out.append(f"{'  ' * (depth + 1)}{rng} {text}{doc}")
    if hidden:
        out.append(f"  (+{hidden} small nested helpers not shown)")
    return out


def several(args: dict, key: str) -> list[str]:
    """'a, b, c' or ["a", "b"] -> its parts (one call instead of several)."""
    v = args.get(key, "")
    parts = v if isinstance(v, list) else re.split(r"\s*,\s*", str(v))
    return [str(x).strip() for x in parts if str(x).strip()][:12]


MARKERS = (".git", "package.json", "pyproject.toml", "go.mod", "Cargo.toml", "pom.xml", "composer.json")


def locate(args: dict) -> dict:
    """Accepts the paths Claude really uses: absolute ones, files of another project, and paths relative to a
    sub-folder (src/a.js when the index knows app/src/a.js)."""
    path = args.get("path")
    if not isinstance(path, str) or not path.strip() or "," in path:
        return args
    raw = path.strip()
    m = re.match(r"^/([a-zA-Z])/(.*)", raw) if os.name == "nt" else None  # Git Bash paths
    p = Path(f"{m.group(1)}:/{m.group(2)}" if m else os.path.expanduser(raw))
    root = Path(args.get("root") or os.environ.get("BLUXURY_CONTEXT_ROOT") or os.getcwd()).resolve()
    if p.is_absolute():
        p = p.resolve()
        if p == root:
            return {**args, "path": ""}
        if root in p.parents:
            return {**args, "path": p.relative_to(root).as_posix()}
        if not p.exists() or args.get("root"):
            return args
        base = p if p.is_dir() else p.parent
        new = next((d for d in [base, *base.parents] if any((d / x).exists() for x in MARKERS)), base)
        return {**args, "root": str(new), "path": "" if p == new else p.relative_to(new).as_posix()}
    rel = raw.replace("\\", "/").strip("/")
    while rel.startswith("./"):
        rel = rel[2:]
    if (root / rel).exists():
        return {**args, "path": rel}
    idx = get_index(args.get("root"))
    idx.refresh()
    ends = [f for f in idx.files if f.endswith("/" + rel)]
    return {**args, "path": ends[0] if len(ends) == 1 else rel}


def tool_outline(args: dict) -> str:
    paths = several(args, "path")
    if len(paths) > 1:
        return "\n\n".join(tool_outline(locate({**args, "path": x})) for x in paths)
    idx = get_index(args.get("root"))
    idx.refresh()
    path = str(args.get("path", "")).replace("\\", "/").strip("/")
    with idx.lock:
        if path in idx.files:
            f = idx.files[path]
            if not f["symbols"]:
                return f"{path}: {f['lines']} lines, no functions/classes found ({f['parser']}). Read it directly."
            docs = args.get("docs", False) not in (False, "false", 0)
            if args.get("names_only", False) not in (False, "false", 0):
                kids = defaultdict(list)
                for s in f["symbols"]:
                    if "." in s["qual"]:
                        kids[s["qual"].rsplit(".", 1)[0]].append(s["name"])
                out = [f"{path}:"]
                for s in f["symbols"]:
                    if "." not in s["qual"]:
                        k = kids.get(s["qual"]) or []
                        out.append(f"  {s['kind']} {s['name']}" + (f": {', '.join(k)}" if k else ""))
                return "\n".join(out)
            return "\n".join([f"{path} ({f['lines']} lines; start-end, signature)"] + outline_rows(f["symbols"], docs))
        files = sorted(r for r in idx.files if r.startswith(path + "/") or not path)
    if not files:
        return f"No file or folder {path!r} in the index."
    limit = _i(args, "max_files", 40, 1, 300)
    out = []
    for rel in files[:limit]:
        f = idx.files[rel]
        top = [s for s in f["symbols"] if "." not in s["qual"]]
        names = ", ".join(s["name"] for s in top[:12]) + (f" (+{len(top) - 12})" if len(top) > 12 else "")
        out.append(f"{rel} ({f['lines']} lines){': ' + names if names else ''}")
    if len(files) > limit:
        out.append(f"… {len(files) - limit} more files (raise max_files or use a deeper path)")
    return "\n".join(out)


def tool_call_graph(args: dict) -> str:
    idx = get_index(args.get("root"))
    idx.refresh()
    defs, name = _pick(idx, args)
    if not defs:
        return f"No function named {name!r}. Try find_symbol or search_code."
    direction = str(args.get("direction", "both")).lower()
    depth = _i(args, "depth", 1, 1, 3)
    rel, sym = defs[0]
    out = [f"{sym['qual']} — {rel}:{sym['start']}-{sym['end']}"]
    if len(defs) > 1:
        out[0] += f"   ({len(defs) - 1} other definitions share the name; add path= to choose)"
    if direction in ("callees", "both", "calls"):
        out.append("calls:")
        external = []

        def down(r, s, d, seen):
            for c in idx.model.callees(r, s):
                if c["defs"]:
                    t, q, ln = c["defs"][0]
                    out.append(f"{'  ' * d}{c['line']}: {c['name']} → {t}:{ln} {q}")
                    if d < depth and (t, ln) not in seen:
                        seen.add((t, ln))
                        tgt = next((x for x in idx.files.get(t, {}).get("symbols", [])
                                    if x["start"] == ln and x["qual"] == q), None)
                        if tgt and tgt["kind"] not in CONTAINER_KINDS:
                            down(t, tgt, d + 1, seen)
                elif d == 1:
                    external.append(c["name"])
        down(rel, sym, 1, {(rel, sym["start"])})
        if external:
            out.append("  outside the project / unresolved: " + ", ".join(dict.fromkeys(external)))
    if direction in ("callers", "both"):
        out.append("called by:")

        def up(r, s, d, seen):
            refs = [x for x in idx.sem_references(r, s, 300)
                    if x["conf"] in ("exact", "likely") and x["role"] in ("call", "ref")]
            if not refs and d == 1:
                out.append("  (no callers found)")
            for x in refs:
                enc = idx.model.enclosing(x["file"], x["line"])
                lab = enc["qual"] if enc else "(top level)"
                out.append(f"{'  ' * d}{x['file']}:{x['line']} {lab}" + ("" if x["conf"] == "exact" else " (likely)")
                           + ("" if x["role"] == "call" else " (used as a value)"))
                if enc and d < depth and (x["file"], enc["start"]) not in seen:
                    seen.add((x["file"], enc["start"]))
                    up(x["file"], enc, d + 1, seen)
        up(rel, sym, 1, {(rel, sym["start"])})
    return "\n".join(out)


def _check_syntax(rel: str, data: bytes) -> bool:
    """False when the file no longer parses (Python: ast; others: tree-sitter error nodes)."""
    if rel.endswith(".py"):
        try:
            ast.parse(data.decode("utf-8", "replace"))
            return True
        except SyntaxError:
            return False
    lang = Index._sem_lang(rel)
    if lang and tslp is not None:
        try:
            return not tslp.get_parser(lang).parse(data).root_node.has_error
        except Exception:  # noqa: BLE001
            return True
    return True


def _write_checked(idx, rel: str, new: bytes) -> str | None:
    p = idx.root / rel
    old = p.read_bytes()
    if _check_syntax(rel, old) and not _check_syntax(rel, new):
        return f"Not written: the change would break the syntax of {rel}. Check brackets/indentation and try again."
    p.write_bytes(new)
    return None


def _one_def(idx, args):
    defs, name = _pick(idx, args)
    if not defs:
        return None, f"No symbol named {name!r} (use the exact name or Class.method; find_symbol to look it up)."
    if len(defs) > 1:
        return None, f"{len(defs)} definitions named {name!r}: " + \
            ", ".join(f"{r}:{s['start']}" for r, s in defs[:8]) + ". Add path= (and line=) to choose one."
    return defs[0], ""


def _line_span(data: bytes, start: int, end: int) -> tuple[int, int]:
    """Byte offsets of lines start..end (1-based, inclusive; the end includes its newline)."""
    offs = [0] + [i + 1 for i, b in enumerate(data) if b == 10]
    a = offs[start - 1] if start - 1 < len(offs) else len(data)
    b = offs[end] if end < len(offs) else len(data)
    return a, b


def _code_bytes(code: str, data: bytes) -> bytes:
    nl = b"\r\n" if b"\r\n" in data[:4000] else b"\n"
    return code.rstrip("\r\n").replace("\r\n", "\n").encode("utf-8").replace(b"\n", nl) + nl


def tool_replace_symbol(args: dict) -> str:
    idx = get_index(args.get("root"))
    idx.refresh()
    d, err = _one_def(idx, args)
    if err:
        return err
    rel, sym = d
    code = str(args.get("code", ""))
    if not code.strip():
        return "Give code= with the full new definition."
    data = (idx.root / rel).read_bytes()
    a, b = _line_span(data, sym["start"], sym["end"])
    err = _write_checked(idx, rel, data[:a] + _code_bytes(code, data) + data[b:])
    if err:
        return err
    idx.refresh()
    n = code.rstrip("\r\n").count("\n") + 1
    return f"Replaced {sym['qual']} in {rel} (lines {sym['start']}-{sym['end']} → {sym['start']}-{sym['start'] + n - 1})."


def tool_insert_code(args: dict) -> str:
    idx = get_index(args.get("root"))
    idx.refresh()
    d, err = _one_def(idx, args)
    if err:
        return err
    rel, sym = d
    code = str(args.get("code", ""))
    if not code.strip():
        return "Give code= to insert."
    before = str(args.get("position", "after")).lower() == "before"
    data = (idx.root / rel).read_bytes()
    block = _code_bytes(code, data)
    nl = b"\r\n" if b"\r\n" in data[:4000] else b"\n"
    if before:
        lead = lead_comment(read_lines(idx.root, rel), sym["start"])
        a = _line_span(data, lead, lead)[0]
        new, at = data[:a] + block + nl + data[a:], lead
    else:
        b = _line_span(data, sym["start"], sym["end"])[1]
        if b and data[b - 1:b] != b"\n":
            block = nl + block
        new, at = data[:b] + nl + block + data[b:], sym["end"] + 2
    err = _write_checked(idx, rel, new)
    if err:
        return err
    idx.refresh()
    return f"Inserted {code.rstrip(chr(10)).count(chr(10)) + 1} lines {'before' if before else 'after'} {sym['qual']} " \
        f"in {rel} (at line {at})."


def tool_rename_symbol(args: dict) -> str:
    idx = get_index(args.get("root"))
    idx.refresh()
    d, err = _one_def(idx, args)
    if err:
        return err
    rel, sym = d
    new_name = str(args.get("new_name", "")).strip()
    if not re.fullmatch(r"[A-Za-z_$][\w$]*", new_name):
        return "Give new_name= (a valid identifier)."
    apply = args.get("apply", False) not in (False, "false", 0)
    with_likely = args.get("include_likely", True) not in (False, "false", 0)
    refs = idx.sem_references(rel, sym, 5000)
    keep = [r for r in refs if "start" in r and r["name"] == sym["name"] and
            (r["conf"] == "exact" or (with_likely and r["conf"] == "likely"))]
    occs, _, _ = idx.model.file(rel)
    near = [o for o in occs if o.name == sym["name"] and sym["start"] <= o.line <= sym["start"] + 3]
    head = next((o for o in near if o.role == "def"), near[0] if near else None)
    if head is None:
        return f"Could not find the name of {sym['qual']} on its definition line in {rel}."
    edits = defaultdict(set)
    edits[rel].add((head.start, head.end, head.line))
    for r in keep:
        edits[r["file"]].add((r["start"], r["end"], r["line"]))
    skipped = [r for r in refs if r not in keep and r["name"] == sym["name"]]
    alias_uses = sum(1 for r in refs if r["name"] != sym["name"])
    total = sum(len(v) for v in edits.values())
    summary = [f"rename {sym['qual']} → {new_name}: {total} places in {len(edits)} files" +
               (f" ({alias_uses} uses under an import alias stay as they are)" if alias_uses else "") +
               (f"; NOT changed: {len(skipped)} uncertain (" + ", ".join(f"{r['file']}:{r['line']}" for r in skipped[:6]) +
                (" …" if len(skipped) > 6 else "") + ")" if skipped else "")]
    for f, spots in sorted(edits.items()):
        summary.append(f"  {f}: lines " + ", ".join(str(x[2]) for x in sorted(spots))[:200])
    if not apply:
        return "\n".join(summary) + "\n(preview only: call again with apply=true to write)"
    old_b, new_b = sym["name"].encode(), new_name.encode()
    written = {}
    for f, spots in edits.items():
        orig = (idx.root / f).read_bytes()
        data = orig
        for s0, e0, _ in sorted(spots, reverse=True):
            if data[s0:e0] != old_b:
                return f"Stopped: {f} changed since it was read (offset {s0}); nothing was written. Try again."
            data = data[:s0] + new_b + data[e0:]
        if _check_syntax(f, orig) and not _check_syntax(f, data):
            return f"Stopped: renaming would break the syntax of {f}; nothing was written."
        written[f] = data
    for f, data in written.items():
        (idx.root / f).write_bytes(data)
    idx.refresh()
    return "\n".join(summary) + "\nDone. Files changed on disk: Read them again before using Edit on them."


SIDE = re.compile(r"(^|/)(tests?|__tests__|spec|scripts|migrations|fixtures|examples?|benchmarks?|docs)/|[._](test|spec)\."
                  r"|(^|/)(bench|test_)", re.I)
MAP_ROWS = 8


def tool_repo_map(args: dict) -> str:
    idx = get_index(args.get("root"))
    idx.refresh()
    budget = _i(args, "max_tokens", 1500, 200, 8000) * 4  # ~4 characters per token
    pr = idx.ranks()
    focus_terms = set(query_tokens(str(args.get("focus", ""))))
    path = str(args.get("path", "")).replace("\\", "/").strip("/")

    def boost(rel):
        if not focus_terms:
            return 1.0
        f = idx.files[rel]
        names = Counter(t for s in f["symbols"] for t in set(tokens(s["qual"])))
        density = sum(names[t] for t in focus_terms) / math.sqrt(len(f["symbols"]) or 1)
        in_path = len(focus_terms & set(tokens(rel))) / len(focus_terms)
        return (1 + 3 * density) * (1 + 6 * in_path) ** 2

    def weight(rel):  # tests and helper scripts use everything, but they aren't what the project is
        return 0.15 if SIDE.search(rel) and not focus_terms else 1.0

    files = [r for r in pr if idx.files[r]["symbols"] and (not path or r.startswith(path))]
    files.sort(key=lambda r: -pr[r] * boost(r) * weight(r))
    out, used = [], 0
    for rel in files:
        f = idx.files[rel]
        block = [f"{rel}:"]
        keep = [s for s in f["symbols"] if s["qual"].count(".") <= 1 and (s["end"] - s["start"] >= 2 or s["kind"] == "class")]
        if focus_terms:  # symbols about the topic first
            keep.sort(key=lambda s: -len(focus_terms & set(tokens(s["qual"] + " " + s["sig"]))))
        for s in keep[:MAP_ROWS]:
            sig = re.sub(r"^(export\s+(default\s+)?)?(function\*?|def|func|fn)\s+", "", label(s))
            block.append(f"  {'  ' * s['qual'].count('.')}{s['start']}: {sig if len(sig) <= 90 else sig[:89] + '…'}")
        text = "\n".join(block) + (f"\n  … +{len(keep) - MAP_ROWS} more" if len(keep) > MAP_ROWS else "")
        if used + len(text) > budget:
            if not out:
                out.append(text[:budget])
            break
        out.append(text)
        used += len(text)
    shown = len(out)
    return "\n".join(out) + f"\n\n({shown} of {len(files)} files with code shown, most connected first; "\
        "use focus= to rank around a topic, outline / find_symbol for details)"


def tool_index_status(args: dict) -> str:
    idx = get_index(args.get("root"))
    idx.refresh()
    return json.dumps(idx.status(), indent=1)


ROOT_PROP = {"root": {"type": "string", "description": "Project folder (default: the session's folder)"}}
TOOLS = [
    {"name": "repo_map",
     "description": "Compact map of the project: the most connected files and their functions/classes with line numbers, "
                    "within a token budget. Start here in an unfamiliar project instead of reading files.",
     "inputSchema": {"type": "object", "properties": {
         "focus": {"type": "string", "description": "Optional topic or names to rank the map around"},
         "path": {"type": "string", "description": "Optional sub-folder"},
         "max_tokens": {"type": "integer", "description": "Size budget (default 1500)"}, **ROOT_PROP}},
     "handler": tool_repo_map},
    {"name": "outline",
     "description": "Names, kinds, line ranges and signatures of every function/class/method in a file (no bodies), "
                    "or a one-line summary per file for a folder. Much cheaper than reading the file.",
     "inputSchema": {"type": "object", "properties": {
         "path": {"type": "string", "description": "File or folder; several files: comma-separated"},
         "names_only": {"type": "boolean", "description": "Just names, grouped by class (smallest output)"},
         "docs": {"type": "boolean", "description": "Add each symbol's first doc line"},
         "max_files": {"type": "integer"}, **ROOT_PROP}, "required": ["path"]},
     "handler": tool_outline},
    {"name": "find_symbol",
     "description": "Exact lookup of a function, class or method by name (or Class.method). Returns just its lines. "
                    "Use include_body=false to get only the signature.",
     "inputSchema": {"type": "object", "properties": {
         "name": {"type": "string", "description": "Name or Class.method; several: comma-separated"},
         "path": {"type": "string", "description": "Optional: only files containing this"},
         "include_body": {"type": "boolean"}, "max_lines": {"type": "integer"}, "limit": {"type": "integer"},
         **ROOT_PROP}, "required": ["name"]},
     "handler": tool_find_symbol},
    {"name": "find_references",
     "description": "Every place that really uses one definition: follows imports, aliases and re-exports; skips "
                    "comments, strings and other things that share the name. Each line: role (call/import/ref/type) "
                    "and the function it is in. engine='lsp' asks the language server when one is installed.",
     "inputSchema": {"type": "object", "properties": {
         "name": {"type": "string", "description": "Name or Class.method"},
         "path": {"type": "string", "description": "File of the definition, when several share the name"},
         "line": {"type": "integer", "description": "A line inside the definition, to choose one"},
         "include_possible": {"type": "boolean", "description": "Also list uncertain matches"},
         "engine": {"type": "string", "enum": ["syntax", "lsp"]},
         "limit": {"type": "integer"}, **ROOT_PROP},
         "required": ["name"]},
     "handler": tool_find_references},
    {"name": "call_graph",
     "description": "What a function calls (each resolved to file:line) and who calls it, optionally a few levels "
                    "deep. Trace a flow without opening files.",
     "inputSchema": {"type": "object", "properties": {
         "name": {"type": "string"}, "path": {"type": "string"}, "line": {"type": "integer"},
         "direction": {"type": "string", "enum": ["callers", "callees", "both"]},
         "depth": {"type": "integer", "description": "1-3 (default 1)"}, **ROOT_PROP}, "required": ["name"]},
     "handler": tool_call_graph},
    {"name": "replace_symbol",
     "description": "Replace a whole function/class/method (exactly the lines find_symbol shows) with new code. "
                    "Cheaper than Read + Edit. Refuses a change that breaks the file's syntax.",
     "inputSchema": {"type": "object", "properties": {
         "name": {"type": "string"}, "path": {"type": "string"}, "line": {"type": "integer"},
         "code": {"type": "string", "description": "The complete new definition, with its indentation"}, **ROOT_PROP},
         "required": ["name", "code"]},
     "handler": tool_replace_symbol},
    {"name": "insert_code",
     "description": "Insert code right after (or before) a function/class/method.",
     "inputSchema": {"type": "object", "properties": {
         "name": {"type": "string"}, "path": {"type": "string"}, "line": {"type": "integer"},
         "code": {"type": "string"}, "position": {"type": "string", "enum": ["after", "before"]}, **ROOT_PROP},
         "required": ["name", "code"]},
     "handler": tool_insert_code},
    {"name": "rename_symbol",
     "description": "Rename a definition and every real use of it across the project (imports and aliases "
                    "included; unrelated things with the same name left alone). Preview first; apply=true writes.",
     "inputSchema": {"type": "object", "properties": {
         "name": {"type": "string"}, "new_name": {"type": "string"}, "path": {"type": "string"},
         "line": {"type": "integer"}, "apply": {"type": "boolean"},
         "include_likely": {"type": "boolean", "description": "Also rename likely-but-unprovable uses (default true)"},
         **ROOT_PROP}, "required": ["name", "new_name"]},
     "handler": tool_rename_symbol},
    {"name": "search_code",
     "description": "Find code from a plain-English question or keywords when you don't know the name. Hybrid keyword + "
                    "meaning search over whole functions; returns small windows with file:line and the function name.",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string"}, "k": {"type": "integer", "description": "Results (default 6)"},
         "path": {"type": "string", "description": "Optional: only files containing this"},
         "max_lines": {"type": "integer", "description": "Lines per result (default 40)"}, **ROOT_PROP},
         "required": ["query"]},
     "handler": tool_search_code},
    {"name": "index_status",
     "description": "How much of the project is indexed, which parsers/languages are used.",
     "inputSchema": {"type": "object", "properties": {**ROOT_PROP}}, "handler": tool_index_status},
]


# Claude Code hides MCP tools behind a search step unless they say otherwise; these four are the everyday ones,
# the rest stay hidden until needed.
for _t in TOOLS:
    if _t["name"] in ("outline", "find_symbol", "find_references", "search_code"):
        _t["_meta"] = {"anthropic/alwaysLoad": True}
INSTRUCTIONS = ("Reading code costs the most tokens. Use these instead of cat/sed/grep/Read on code: outline (a file's "
                "functions with lines), find_symbol (just the functions you name; several at once), find_references "
                "(real uses through imports), search_code (plain-English question), repo_map (project overview), "
                "call_graph (a flow through files), replace_symbol / insert_code / rename_symbol (edit by name without "
                "reading the file). Paths may be absolute, also in another project.")


# ------------------------------------------------------------------ savings stats (savings_report.py)
def record_stats(tool: str, args: dict, text: str):
    """One line per tool call: characters returned, and — only where it is clear — what Claude would otherwise
    have read: the whole file(s) for find_symbol / outline of a file, the top result's file for search_code.
    Other tools are counted without claiming a saving."""
    if os.environ.get("BLUXURY_CONTEXT_STATS") == "0":
        return
    try:
        idx = get_index(args.get("root"))
        sizes = {rel: f["size"] for rel, f in idx.files.items()}
        instead = 0
        if tool == "find_symbol":
            files = dict.fromkeys(re.findall(r"^── (.+?):\d+", text, re.M))
            instead = sum(sizes.get(f, 0) for f in files)
        elif tool == "outline":
            instead = sum(sizes.get(x.replace("\\", "/").strip("/"), 0) for x in several(args, "path"))
        elif tool == "search_code":
            m = re.search(r"^── (.+?):\d+", text, re.M)
            instead = sizes.get(m.group(1), 0) if m else 0
        line = {"t": int(time.time()), "tool": tool, "cwd": str(idx.root), "used": len(text),
                "instead": instead if instead > len(text) else 0}
        with open(STORE / "stats.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")
    except Exception:  # noqa: BLE001  stats must never break a tool call
        pass


# ------------------------------------------------------------------ MCP over stdio
def reply(mid, result=None, error=None):
    msg = {"jsonrpc": "2.0", "id": mid}
    msg["error" if error else "result"] = error or result
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


def main():
    sys.stdin.reconfigure(encoding="utf-8")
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
        if mid is None:
            continue
        try:
            if method == "initialize":
                reply(mid, {"protocolVersion": msg.get("params", {}).get("protocolVersion", "2025-06-18"),
                            "capabilities": {"tools": {}}, "instructions": INSTRUCTIONS,
                            "serverInfo": {"name": "bluxury-context", "version": VERSION}})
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
                    call_args = locate(p.get("arguments") or {})
                    text, err = t["handler"](call_args), False
                    record_stats(t["name"], call_args, text)
                    (STORE / "last_tool").touch()  # the hooks' reminder stays quiet while the tools are used
                except Exception as exc:  # noqa: BLE001
                    text, err = f"{type(exc).__name__}: {exc}", True
                reply(mid, {"content": [{"type": "text", "text": text}], "isError": err})
            else:
                reply(mid, error={"code": -32601, "message": f"method not found: {method}"})
        except Exception as exc:  # noqa: BLE001
            reply(mid, error={"code": -32603, "message": str(exc)})


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--index":  # pre-build: python server.py --index <folder>
        ix = get_index(sys.argv[2])
        ix.refresh()
        if ix._worker:
            ix._worker.join()
        print(json.dumps(ix.status(), indent=1))
    elif len(sys.argv) > 2 and sys.argv[1] == "--call":  # debug: python server.py --call <tool> '<json args>'
        t = next(t for t in TOOLS if t["name"] == sys.argv[2])
        sys.stdout.reconfigure(encoding="utf-8")
        print(t["handler"](json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}))
    else:
        main()
