"""Optional exact mode: ask a real language server (pyright, typescript-language-server, gopls, rust-analyzer …).

Used by find_references(engine="lsp") and by bench_refs.py as the answer key. Nothing here is needed for the
normal syntax-tree mode. A server is found on PATH, or set it yourself:
  BLUXURY_CONTEXT_LSP_PYTHON="C:/path/pyright-langserver.exe --stdio"
  BLUXURY_CONTEXT_LSP_TS="C:/path/typescript-language-server.cmd --stdio"
Servers stay running between calls (the first call pays the start-up and project analysis).
"""
from __future__ import annotations

import atexit
import json
import os
import re
import shlex
import shutil
import subprocess
import threading
import time
import urllib.parse
from pathlib import Path

LANGS = {  # language key: (file extensions, languageId per extension, default commands)
    "python": ((".py", ".pyi"), {}, [["pyright-langserver", "--stdio"], ["basedpyright-langserver", "--stdio"],
                                     ["pylsp"]]),
    "ts": ((".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts"),
           {".ts": "typescript", ".tsx": "typescriptreact", ".jsx": "javascriptreact", ".mts": "typescript",
            ".cts": "typescript"}, [["typescript-language-server", "--stdio"]]),
    "go": ((".go",), {}, [["gopls"]]),
    "rust": ((".rs",), {}, [["rust-analyzer"]]),
    "java": ((".java",), {}, [["jdtls"]]),
    "csharp": ((".cs",), {}, [["csharp-ls"]]),
    "cpp": ((".c", ".h", ".cc", ".cpp", ".hpp", ".cxx"), {".c": "c", ".h": "c"}, [["clangd"]]),
    "php": ((".php",), {}, [["intelephense", "--stdio"]]),
    "ruby": ((".rb",), {}, [["solargraph", "stdio"]]),
}
_servers: dict[tuple[str, str], "Client"] = {}
_lock = threading.Lock()


def lang_key(rel: str) -> str | None:
    ext = Path(rel).suffix.lower()
    return next((k for k, (exts, _, _) in LANGS.items() if ext in exts), None)


def language_id(rel: str) -> str:
    key = lang_key(rel) or ""
    ext = Path(rel).suffix.lower()
    ids = LANGS.get(key, ((), {}, []))[1]
    if ext in ids:
        return ids[ext]
    return {"python": "python", "ts": "javascript", "go": "go", "rust": "rust", "java": "java", "csharp": "csharp",
            "cpp": "cpp", "php": "php", "ruby": "ruby"}.get(key, "plaintext")


def command(key: str) -> list[str] | None:
    env = os.environ.get(f"BLUXURY_CONTEXT_LSP_{key.upper()}")
    if env:
        parts = shlex.split(env, posix=os.name != "nt")
        return [p.strip('"') for p in parts]
    for cmd in LANGS[key][2]:
        exe = shutil.which(cmd[0])
        if exe:
            return [exe] + cmd[1:]
    return None


def uri(p: Path) -> str:
    return p.resolve().as_uri()


def from_uri(u: str) -> Path:
    path = urllib.parse.unquote(urllib.parse.urlparse(u).path)
    if re.match(r"^/[A-Za-z]:", path):
        path = path[1:]
    return Path(path)


class Client:
    def __init__(self, cmd: list[str], root: Path):
        self.root = root
        self.proc = subprocess.Popen(cmd, cwd=str(root), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL)
        self.next_id = 0
        self.pending: dict[int, dict] = {}
        self.cv = threading.Condition()
        self.opened: set[str] = set()
        threading.Thread(target=self._read, daemon=True).start()
        self.request("initialize", {
            "processId": os.getpid(), "rootUri": uri(root), "rootPath": str(root),
            "workspaceFolders": [{"uri": uri(root), "name": root.name}],
            "capabilities": {"textDocument": {"references": {}, "synchronization": {"didSave": False}},
                             "workspace": {"workspaceFolders": True, "configuration": True}},
            "initializationOptions": {}}, timeout=120)
        self.notify("initialized", {})
        # some servers (pyright) start analysing only after the first configuration push
        self.notify("workspace/didChangeConfiguration", {"settings": {}})

    def _send(self, msg: dict):
        data = json.dumps(msg).encode("utf-8")
        self.proc.stdin.write(b"Content-Length: %d\r\n\r\n" % len(data) + data)
        self.proc.stdin.flush()

    def _read(self):
        out = self.proc.stdout
        while True:
            length = 0
            while True:
                line = out.readline()
                if not line:
                    return
                line = line.strip()
                if not line:
                    break
                if line.lower().startswith(b"content-length:"):
                    length = int(line.split(b":")[1])
            msg = json.loads(out.read(length).decode("utf-8", "replace"))
            if "method" in msg and "id" in msg:  # a request from the server: answer with something harmless
                result = None
                if msg["method"] == "workspace/configuration":
                    result = [{} for _ in msg.get("params", {}).get("items", [])]
                elif msg["method"] == "workspace/workspaceFolders":
                    result = [{"uri": uri(self.root), "name": self.root.name}]
                try:
                    self._send({"jsonrpc": "2.0", "id": msg["id"], "result": result})
                except OSError:
                    return
            elif "id" in msg:
                with self.cv:
                    self.pending[msg["id"]] = msg
                    self.cv.notify_all()

    def notify(self, method: str, params: dict):
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def request(self, method: str, params: dict, timeout: float = 60):
        with self.cv:
            self.next_id += 1
            mid = self.next_id
        self._send({"jsonrpc": "2.0", "id": mid, "method": method, "params": params})
        end = time.time() + timeout
        with self.cv:
            while mid not in self.pending:
                left = end - time.time()
                if left <= 0 or self.proc.poll() is not None:
                    raise TimeoutError(f"{method}: no answer from the language server")
                self.cv.wait(left)
            msg = self.pending.pop(mid)
        if "error" in msg:
            raise RuntimeError(msg["error"].get("message", "language server error"))
        return msg.get("result")

    def open(self, rel: str):
        if rel in self.opened:
            return
        p = self.root / rel
        try:
            text = p.read_text("utf-8", errors="replace")
        except OSError:
            return
        self.notify("textDocument/didOpen", {"textDocument": {"uri": uri(p), "languageId": language_id(rel),
                                                              "version": 1, "text": text}})
        self.opened.add(rel)

    def close(self):
        try:
            self.request("shutdown", {}, timeout=5)
            self.notify("exit", {})
        except Exception:  # noqa: BLE001
            pass
        try:
            self.proc.kill()
        except Exception:  # noqa: BLE001
            pass


def client_for(root: Path, rel: str) -> "Client | str":
    key = lang_key(rel)
    if not key:
        return f"No language server is known for {Path(rel).suffix} files."
    cmd = command(key)
    if not cmd:
        names = ", ".join(c[0] for c in LANGS[key][2])
        return (f"No language server found for {key} ({names}). Install one, or set BLUXURY_CONTEXT_LSP_{key.upper()} "
                f"to its command. The default engine (syntax) works without it.")
    with _lock:
        c = _servers.get((str(root), key))
        if c is None or c.proc.poll() is not None:
            c = Client(cmd, root)
            _servers[(str(root), key)] = c
    return c


def name_position(text: str, sym: dict) -> tuple[int, int] | None:
    """0-based (line, UTF-16 column) of the symbol's name on its definition line(s)."""
    lines = text.splitlines()
    rx = re.compile(rf"(?<![\w$]){re.escape(sym['name'])}(?![\w$])")
    for ln in range(sym["start"], min(sym["start"] + 4, len(lines) + 1)):
        line = lines[ln - 1]
        # skip keywords like `def`/`function`/`class` and decorators: first match after them
        m = rx.search(line)
        if m and not line.lstrip().startswith("@"):
            return ln - 1, len(line[:m.start()].encode("utf-16-le")) // 2
    return None


def references(root: Path, rel: str, sym: dict, candidates: list[str] | None = None,
               timeout: float = 90) -> list[tuple[str, int]] | str:
    """[(file, line)] of every reference to sym (definition excluded), or a message saying why not."""
    c = client_for(root, rel)
    if isinstance(c, str):
        return c
    text = (root / rel).read_text("utf-8", errors="replace")
    pos = name_position(text, sym)
    if pos is None:
        return f"Could not find {sym['name']} on its definition line."
    c.open(rel)
    key = lang_key(rel)
    for f in (candidates or [])[:300]:  # servers without a project file only search open files
        if lang_key(f) == key:
            c.open(f)
    try:
        res = c.request("textDocument/references", {"textDocument": {"uri": uri(root / rel)},
                                                    "position": {"line": pos[0], "character": pos[1]},
                                                    "context": {"includeDeclaration": False}}, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return f"Language server failed: {exc}"
    out = set()
    rroot = str(root.resolve()).lower()
    for loc in res or []:
        p = from_uri(loc["uri"])
        sp = str(p.resolve())
        if not sp.lower().startswith(rroot):
            continue
        r = sp[len(rroot):].lstrip("\\/").replace("\\", "/")
        ln = loc["range"]["start"]["line"] + 1
        if (r, ln) != (rel, sym["start"]):
            out.add((r, ln))
    return sorted(out)


@atexit.register
def _shutdown():
    for c in list(_servers.values()):
        c.close()
