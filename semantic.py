"""Code understanding for bluxury-context: which definition a name really means.

Text search finds every place a word appears. This module reads the syntax tree instead:
  - occurrences: every identifier in a file (never comments or strings), with its role
      def / import / call / type / ref, and for `a.b` the receiver `a`
  - imports: what each file imports, from which project file, under which local name (aliases included)
  - binding: for a name used in a file, which definition it refers to: a local one, an imported one
      (following re-exports such as index.ts), one of the same package, or something external
Each reference gets a confidence:
  exact    resolved through definitions/imports (or self/this inside the same class)
  likely   not provable without types, but only one definition in the project fits
  possible a same-named member of an unknown object while other definitions share the name
Works with tree-sitter for every language; Python also works without it (built-in ast).
"""
from __future__ import annotations

import ast
import re
import threading
from collections import defaultdict
from pathlib import PurePosixPath

try:
    import tree_sitter_language_pack as tslp
except Exception:  # noqa: BLE001
    tslp = None

IDENT = re.compile(r"(^identifier$|_identifier$|^name$|^constant$|^simple_identifier$|^type_identifier$|"
                   r"^field_identifier$|^property_identifier$|^shorthand_property_identifier(_pattern)?$|"
                   r"^namespace_identifier$|^package_identifier$)")
DEF_PARENT = re.compile(r"(function|method|class|struct|interface|enum|trait|impl|module|constructor|protocol|record|"
                        r"union|namespace|type_alias|type_spec|const_spec|var_spec|variable_declarator|"
                        r"lexical_declaration|assignment|const_item|static_item|type_item|field_declaration|"
                        r"property_declaration|public_field_definition|method_signature)")
CALL_PARENT = re.compile(r"(call|invocation|new_expression|object_creation|decorator)")
MEMBER_PARENT = re.compile(r"(member_expression|attribute|selector_expression|field_expression|"
                           r"member_access_expression|navigation_expression|scoped_identifier|field_access|"
                           r"scoped_call_expression|qualified_identifier|nested_identifier|member_call_expression)")
SELF = {"self", "this", "cls", "Self", "super"}
GENERIC_METHODS = set("""wait start stop run get set put post close open send read write update add remove delete
call execute exec load save init reset clear append pop push keys values items join split format parse render
emit on off next done connect disconnect flush commit query fetch create build apply handle process list find
search sort filter map reduce copy clone close dispose destroy show hide toggle enable disable submit cancel
""".split())
PKG_SCOPE = {"go", "java", "kotlin", "csharp", "scala", "swift", "dart"}  # same folder = same namespace
JS_EXT = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".vue", ".svelte", ".d.ts")


class Occ(tuple):
    """(name, line, start_byte, end_byte, role, receiver)"""
    __slots__ = ()
    name = property(lambda s: s[0])
    line = property(lambda s: s[1])
    start = property(lambda s: s[2])
    end = property(lambda s: s[3])
    role = property(lambda s: s[4])
    recv = property(lambda s: s[5])


def _txt(n) -> str:
    t = n.text
    return t.decode("utf-8", "replace") if isinstance(t, (bytes, bytearray)) else str(t)


# ------------------------------------------------------------------ occurrences
def ts_occurrences(lang: str, data: bytes) -> list[Occ]:
    tree = tslp.get_parser(lang).parse(data)
    out = []
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.child_count:
            t = node.type
            if "comment" in t or t in ("string_content", "string_fragment"):
                continue
            stack.extend(reversed(node.children))
            continue
        if not IDENT.search(node.type):
            continue
        name = _txt(node)
        if not name or not (name[0].isalpha() or name[0] in "_$"):
            continue
        out.append(Occ((name, node.start_point[0] + 1, node.start_byte, node.end_byte, *_role(node))))
    return out


def _field_of(parent, node) -> str | None:
    for i in range(parent.child_count):
        if parent.children[i].id == node.id:
            return parent.field_name_for_child(i)
    return None


def _role(node) -> tuple[str, str]:
    p = node.parent
    if p is None:
        return "ref", ""
    anc, depth = p, 0
    while anc is not None and depth < 5:  # import / use / using / include statements
        if re.search(r"(import|use_declaration|use_list|using_directive|require_call|preproc_include)", anc.type):
            return "import", ""
        anc, depth = anc.parent, depth + 1
    pt, field = p.type, _field_of(p, node)
    recv = ""
    target = node
    if MEMBER_PARENT.search(pt):
        kids = [c for c in p.children if c.is_named]
        if kids and kids[-1].id == node.id and len(kids) > 1:  # a.b → b, receiver a
            recv = _txt(kids[0])[:60]
            target = p
            pt2 = p.parent.type if p.parent is not None else ""
            if p.parent is not None and CALL_PARENT.search(pt2) and _field_of(p.parent, p) in (None, "function", "name",
                                                                                                 "constructor", "type"):
                return "call", recv
            return "ref", recv
        if kids and kids[0].id == node.id:
            return "ref", ""
    if CALL_PARENT.search(pt) and field in ("function", "name", "constructor", "type", None) and target is node:
        first = next((c for c in p.children if c.is_named), None)
        if first is not None and first.id == node.id or field in ("function", "name", "constructor"):
            return "call", recv
    if (field == "key" and pt in ("pair", "property_assignment", "field_initializer", "initializer_pair")) or \
            (pt in ("keyword_argument", "named_argument") and field == "name"):
        return "key", ""  # { name: … } / f(name=…): a label, not a use
    if field == "name" and DEF_PARENT.search(pt):
        return "def", ""
    if field in ("declarator", "left") and DEF_PARENT.search(pt) and ("declarator" in pt or "assignment" in pt
                                                                       or "spec" in pt):
        return "def", ""
    if pt in ("variable_declarator",) and field == "name":
        return "def", ""
    if "type" in node.type and node.type != "identifier":
        return "type", ""
    return "ref", recv


def py_occurrences(text: str) -> list[Occ]:
    """Python without tree-sitter: the built-in ast, byte offsets computed from line starts."""
    tree = ast.parse(text)
    raw = text.encode("utf-8")
    starts = [0]
    for i, b in enumerate(raw):
        if b == 10:
            starts.append(i + 1)
    lines = text.splitlines()

    def at(line, col, name, role, recv=""):
        s = starts[line - 1] + col
        out.append(Occ((name, line, s, s + len(name.encode("utf-8")), role, recv)))

    def find_in_line(line, name, from_col=0):
        src = lines[line - 1].encode("utf-8") if line <= len(lines) else b""
        m = re.search(rb"(?<![\w])" + re.escape(name.encode()) + rb"(?![\w])", src[from_col:])
        return from_col + m.start() if m else None

    out: list[Occ] = []
    calls = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    for n in ast.walk(tree):
        if isinstance(n, ast.Name):
            at(n.lineno, n.col_offset, n.id, "call" if id(n) in calls else ("def" if isinstance(n.ctx, ast.Store) else "ref"))
        elif isinstance(n, ast.Attribute):
            c = n.end_col_offset - len(n.attr.encode("utf-8"))
            if c >= 0:
                recv = ast.unparse(n.value)[:60] if hasattr(ast, "unparse") else ""
                at(n.end_lineno, c, n.attr, "call" if id(n) in calls else "ref", recv)
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            c = find_in_line(n.lineno, n.name, n.col_offset)
            if c is not None:
                at(n.lineno, c, n.name, "def")
        elif isinstance(n, ast.arg):
            at(n.lineno, n.col_offset, n.arg, "def")
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                ln = getattr(a, "lineno", n.lineno)
                for part in [a.name.split(".")[-1]] + ([a.asname] if a.asname else []):
                    c = find_in_line(ln, part, getattr(a, "col_offset", 0))
                    if c is not None:
                        at(ln, c, part, "import")
    # assignments at module/class level are definitions (constants)
    for n in ast.walk(tree):
        if isinstance(n, (ast.Assign, ast.AnnAssign)):
            for t in (n.targets if isinstance(n, ast.Assign) else [n.target]):
                if isinstance(t, ast.Name):
                    for i, o in enumerate(out):
                        if o.line == t.lineno and o.start == starts[t.lineno - 1] + t.col_offset:
                            out[i] = Occ((o.name, o.line, o.start, o.end, "def", ""))
    out.sort(key=lambda o: o.start)
    return out


# ------------------------------------------------------------------ imports
PY_FROM = re.compile(r"^[ \t]*from[ \t]+(\.*[\w.]*)[ \t]+import[ \t]+(\([^)]*\)|[^\n#]+)", re.M)
PY_IMPORT = re.compile(r"^[ \t]*import[ \t]+([^\n#]+)", re.M)
JS_IMPORT = re.compile(r"\bimport\s+(?:type\s+)?([\w$]+\s*,?\s*)?(\{[^}]*\})?\s*(?:\*\s+as\s+([\w$]+))?\s*from\s*"
                       r"['\"]([^'\"]+)['\"]", re.S)
JS_REEXPORT = re.compile(r"\bexport\s+(?:type\s+)?(\{[^}]*\}|\*(?:\s+as\s+([\w$]+))?)\s*from\s*['\"]([^'\"]+)['\"]", re.S)
JS_REQUIRE = re.compile(r"\b(?:const|let|var)\s+(\{[^}]*\}|[\w$]+)\s*=\s*require\(\s*['\"]([^'\"]+)['\"]\s*\)")
GO_IMPORT = re.compile(r"^\s*(?:import\s+)?(?:([\w.]+)\s+)?\"([^\"]+)\"", re.M)
JAVA_IMPORT = re.compile(r"^\s*import\s+(?:static\s+)?([\w.]+)(?:\.\*)?\s*;?", re.M)
RUST_USE = re.compile(r"^\s*(?:pub\s+)?use\s+([^;]+);", re.M)


def _names(spec: str) -> list[tuple[str, str]]:
    """'{ a, b as c, type D }' → [(a, a), (b, c), (D, D)]: (original, local)."""
    out = []
    for part in spec.strip("{}() \n").split(","):
        part = re.sub(r"^\s*type\s+", "", part).strip()
        if not part or part.startswith("//"):
            continue
        m = re.match(r"([\w$*.]+)(?:\s+as\s+([\w$]+)|\s*:\s*([\w$]+))?", part)
        if m:
            out.append((m.group(1), m.group(2) or m.group(3) or m.group(1)))
    return out


def parse_imports(rel: str, text: str, lang: str) -> dict:
    """{'names': {local: (module, original)}, 'ns': {local: module}, 'star': [module], 'reexp': {name: (module, orig)},
        'reexp_star': [module]}  (module strings unresolved)"""
    d = {"names": {}, "ns": {}, "star": [], "reexp": {}, "reexp_star": []}
    if lang == "python":
        for m in PY_FROM.finditer(text):
            mod, spec = m.group(1), m.group(2)
            for orig, local in _names(spec):
                if orig == "*":
                    d["star"].append(mod)
                else:  # `from pkg import sub` may be a module too
                    d["names"][local] = (mod, orig)
                    d["ns"].setdefault(local, (mod.rstrip(".") + "." + orig) if not mod.endswith(".") else mod + orig)
        for m in PY_IMPORT.finditer(text):
            for orig, local in _names(m.group(1)):
                d["ns"][local if local != orig else orig.split(".")[0]] = orig if local != orig else orig.split(".")[0]
                if local == orig and "." in orig:
                    d["ns"][orig] = orig
    elif lang in ("javascript", "typescript", "tsx", "vue", "svelte", "astro") or rel.endswith(JS_EXT):
        for m in JS_IMPORT.finditer(text):
            default, named, ns, mod = m.groups()
            if default and default.strip(" ,"):
                d["names"][default.strip(" ,")] = (mod, "default")
            for orig, local in _names(named or ""):
                d["names"][local] = (mod, orig)
            if ns:
                d["ns"][ns] = mod
        for m in JS_REQUIRE.finditer(text):
            spec, mod = m.groups()
            if spec.startswith("{"):
                for orig, local in _names(spec):
                    d["names"][local] = (mod, orig)
            else:
                d["ns"][spec] = mod
        for m in JS_REEXPORT.finditer(text):
            spec, as_ns, mod = m.groups()
            if spec.startswith("{"):
                for orig, local in _names(spec):
                    d["reexp"][local] = (mod, orig)
            elif as_ns:
                d["reexp"][as_ns] = (mod, "*")
            else:
                d["reexp_star"].append(mod)
        # `export { a as b }` without from: an alias of a local name
        for m in re.finditer(r"\bexport\s+\{([^}]*)\}(?!\s*from)", text):
            for orig, local in _names(m.group(1)):
                if orig != local:
                    d["reexp"][local] = ("", orig)
        if re.search(r"\bexport\s+default\s+(?:async\s+)?(?:function|class)\s+([\w$]+)", text):
            name = re.search(r"\bexport\s+default\s+(?:async\s+)?(?:function|class)\s+([\w$]+)", text).group(1)
            d["reexp"]["default"] = ("", name)
        elif re.search(r"\bexport\s+default\s+([\w$]+)\s*;?\s*$", text, re.M):
            d["reexp"]["default"] = ("", re.search(r"\bexport\s+default\s+([\w$]+)\s*;?\s*$", text, re.M).group(1))
    elif lang == "go":
        blocks = re.findall(r"^import\s*\(([^)]*)\)", text, re.M | re.S) + re.findall(r"^import\s+([^\n(]+)$", text, re.M)
        for b in blocks:
            for m in GO_IMPORT.finditer(b):
                alias, path = m.groups()
                local = alias or path.rstrip("/").split("/")[-1]
                if local not in ("_", "."):
                    d["ns"][local] = path
    elif lang in ("java", "kotlin", "scala"):
        for m in JAVA_IMPORT.finditer(text):
            path = m.group(1)
            d["names"][path.split(".")[-1]] = (path, path.split(".")[-1])
    elif lang == "rust":
        for m in RUST_USE.finditer(text):
            spec = m.group(1).strip()
            mm = re.match(r"(.*)::\{(.*)\}$", spec, re.S)
            items = [(mm.group(1), x) for x in mm.group(2).split(",")] if mm else [(spec.rsplit("::", 1)[0], spec.rsplit("::", 1)[-1])]
            for base, item in items:
                item = item.strip()
                if not item or item == "self":
                    continue
                orig, _, local = item.partition(" as ")
                d["names"][(local or orig).strip()] = (base.strip(), orig.strip())
    return d


# ------------------------------------------------------------------ the project model
class Model:
    """Lazily parsed occurrences and imports for an Index (bluxury-context server), cached by file mtime."""

    def __init__(self, idx, lang_of, read_bytes):
        self.idx = idx
        self.lang_of = lang_of  # rel -> tree-sitter language or None
        self.read_bytes = read_bytes
        self.cache: dict[str, tuple] = {}
        self.lock = threading.RLock()
        self._by_dir = None
        self._by_suffix = None
        self._files_sig = None
        self._ret = None

    # -------------------------------------------------- per file
    def lang(self, rel: str) -> str:
        lg = self.lang_of(rel)
        if lg:
            return lg
        return "python" if rel.endswith(".py") else ""

    def file(self, rel: str) -> tuple[list[Occ], dict, bytes]:
        f = self.idx.files.get(rel)
        key = (f["mtime"], f["size"]) if f else None
        with self.lock:
            c = self.cache.get(rel)
            if c and c[0] == key:
                return c[1], c[2], c[3]
        data = self.read_bytes(rel)
        text = data.decode("utf-8", "replace")
        lang = self.lang(rel)
        occs: list[Occ] = []
        try:
            if self.lang_of(rel) and tslp is not None:
                occs = ts_occurrences(self.lang_of(rel), data)
            elif rel.endswith(".py"):
                occs = py_occurrences(text)
        except Exception:  # noqa: BLE001  unparsable: no occurrences
            occs = []
        imps = parse_imports(rel, text, lang)
        with self.lock:
            if len(self.cache) > 3000:
                self.cache.clear()
            self.cache[rel] = (key, occs, imps, data)
        return occs, imps, data

    # -------------------------------------------------- module resolution
    def _maps(self):
        sig = (len(self.idx.files), next(iter(self.idx.files), ""))
        if self._files_sig != sig:
            by_dir, by_suffix = defaultdict(list), defaultdict(list)
            for rel in self.idx.files:
                p = PurePosixPath(rel)
                by_dir[str(p.parent)].append(rel)
                parts = p.with_suffix("").parts
                for i in range(len(parts)):
                    by_suffix["/".join(parts[i:])].append(rel)
            self._by_dir, self._by_suffix, self._files_sig = by_dir, by_suffix, sig
        return self._by_dir, self._by_suffix

    def resolve_module(self, rel: str, mod: str) -> list[str]:
        """Project files a module string points to ([] = external package)."""
        if not mod:
            return [rel]
        by_dir, by_suffix = self._maps()
        files = self.idx.files
        here = PurePosixPath(rel).parent
        lang = self.lang(rel)
        if lang == "python":
            dots = len(mod) - len(mod.lstrip("."))
            name = mod.lstrip(".").replace(".", "/")
            if dots:
                base = here
                for _ in range(dots - 1):
                    base = base.parent
                cands = [f"{base}/{name}.py", f"{base}/{name}/__init__.py"] if name else [f"{base}/__init__.py"]
                return [_norm(c) for c in cands if _norm(c) in files][:1]
            hits = [f for f in by_suffix.get(name, []) + by_suffix.get(name + "/__init__", []) if f.endswith(".py")]
            return _closest(rel, hits)[:1]
        if rel.endswith(JS_EXT) or lang in ("javascript", "typescript", "tsx"):
            if mod.startswith("."):
                base = _norm(str(here / mod))
            elif mod.startswith(("@/", "~/")):
                base = mod[2:]
                hits = [b for b in ("src/" + base, base, "app/" + base) if any(_norm(b + e) in files or
                                                                               _norm(b + "/index" + e) in files for e in JS_EXT + ("",))]
                base = hits[0] if hits else "src/" + base
            elif mod.startswith("/"):
                base = mod.lstrip("/")
            else:
                return []  # a package from node_modules
            for e in ("",) + JS_EXT:
                if _norm(base + e) in files:
                    return [_norm(base + e)]
            for e in JS_EXT:
                if _norm(base + "/index" + e) in files:
                    return [_norm(base + "/index" + e)]
            return []
        if lang == "go":
            parts = mod.strip("/").split("/")
            for i in range(len(parts)):
                d = "/".join(parts[i:])
                if d in by_dir:
                    return [f for f in by_dir[d] if f.endswith(".go") and not f.endswith("_test.go")]
            return []
        if lang in ("java", "kotlin", "scala"):
            hits = by_suffix.get(mod.replace(".", "/"), [])
            return hits[:1]
        if lang == "rust":
            parts = [p for p in mod.split("::") if p not in ("crate", "self", "super")]
            for i in range(len(parts), 0, -1):
                key = "/".join(parts[:i])
                hits = by_suffix.get(key, []) + by_suffix.get(key + "/mod", [])
                hits = [h for h in hits if h.endswith(".rs")]
                if hits:
                    return _closest(rel, hits)[:1]
            return []
        return []

    # -------------------------------------------------- definitions
    def top_defs(self, rel: str, name: str) -> list[dict]:
        f = self.idx.files.get(rel)
        if not f:
            return []
        return [s for s in f["symbols"] if s["name"] == name and "." not in s["qual"]]

    def export_of(self, rel: str, name: str, seen=None) -> list[tuple[str, dict]]:
        """Definition `name` as exported by project file rel (follows re-exports and aliases)."""
        seen = seen or set()
        if (rel, name) in seen or len(seen) > 12:
            return []
        seen.add((rel, name))
        d = self.top_defs(rel, name)
        if d:
            return [(rel, s) for s in d]
        if rel not in self.idx.files:
            return []
        _, imps, _ = self.file(rel)
        if name in imps["reexp"]:
            mod, orig = imps["reexp"][name]
            for t in self.resolve_module(rel, mod):
                if orig == "*":
                    return [(t, {"name": name, "qual": name, "kind": "module", "start": 1, "end": 1, "sig": t})]
                r = self.export_of(t, orig, seen)
                if r:
                    return r
        if name in imps["names"]:  # imported and re-exported later (`import {x}…; export {x}`)
            mod, orig = imps["names"][name]
            for t in self.resolve_module(rel, mod):
                r = self.export_of(t, orig, seen)
                if r:
                    return r
        for mod in imps["reexp_star"] + imps["star"]:
            for t in self.resolve_module(rel, mod):
                r = self.export_of(t, name, seen)
                if r:
                    return r
        return []

    def binding(self, rel: str, name: str) -> tuple[str, list[tuple[str, dict]]]:
        """What a bare `name` in file rel refers to: ('local'|'import'|'package', defs) or ('external'|'unknown', [])."""
        d = self.top_defs(rel, name)
        if d:
            return "local", [(rel, s) for s in d]
        _, imps, _ = self.file(rel)
        if name in imps["names"]:
            mod, orig = imps["names"][name]
            targets = self.resolve_module(rel, mod)
            if not targets:
                return "external", []
            for t in targets:
                r = self.export_of(t, orig)
                if r:
                    return "import", r
            if self.lang(rel) == "python" and imps["ns"].get(name):  # `from pkg import module`
                mods = self.resolve_module(rel, imps["ns"][name])
                if mods:
                    return "import", [(t, {"name": name, "qual": name, "kind": "module", "start": 1, "end": 1,
                                           "sig": t}) for t in mods]
            return "unresolved", []
        for mod in imps["star"]:
            for t in self.resolve_module(rel, mod):
                r = self.export_of(t, name)
                if r:
                    return "import", r
        lang = self.lang(rel)
        if lang in PKG_SCOPE or lang in ("c", "cpp"):
            by_dir, _ = self._maps()
            same = [(o, s) for o in by_dir[str(PurePosixPath(rel).parent)] if o != rel for s in self.top_defs(o, name)]
            if same:
                return "package", same
        return "unknown", []

    def ns_target(self, rel: str, recv: str) -> list[str] | None:
        """Files a receiver like `utils` / `pkg` (a namespace import) points to, or None."""
        _, imps, _ = self.file(rel)
        recv = recv.strip()
        if recv in imps["ns"]:
            t = self.resolve_module(rel, imps["ns"][recv])
            return t or []
        return None

    # -------------------------------------------------- enclosing symbols
    def enclosing(self, rel: str, line: int) -> dict | None:
        syms = self.idx.files.get(rel, {}).get("symbols", [])
        enc = [s for s in syms if s["start"] <= line <= s["end"]]
        return min(enc, key=lambda s: s["end"] - s["start"]) if enc else None

    def enclosing_class(self, rel: str, line: int) -> str:
        syms = self.idx.files.get(rel, {}).get("symbols", [])
        enc = [s for s in syms if s["start"] <= line <= s["end"] and s["kind"] in
               ("class", "struct", "interface", "trait", "impl", "enum", "object", "module")]
        return min(enc, key=lambda s: s["end"] - s["start"])["qual"] if enc else ""

    def var_type(self, rel: str, line: int, var: str, data: bytes) -> str:
        """Class of a variable / parameter / attribute from the code around it, '' when it can't be told:
        `x = Foo()`, `x = new Foo()`, `x = mod.Foo()`, `x: Foo`, `Foo x = …`, `x := Foo{` / `&Foo{`,
        `x = something.make()` where every `make` in the project declares its return type (`-> Foo`, `): Foo`),
        and `self.x` / `this.x` set anywhere in the class."""
        attr = re.match(r"^(self|this)\.([A-Za-z_$][\w$]*)$", var)
        if not attr and not re.fullmatch(r"[A-Za-z_$][\w$]*", var):
            return ""
        syms = self.idx.files.get(rel, {}).get("symbols", [])
        if attr:  # the whole class body
            cls = [s for s in syms if s["start"] <= line <= s["end"] and s["kind"] in ("class", "struct")]
            scopes = [min(cls, key=lambda s: s["end"] - s["start"])] if cls else []
        else:  # the enclosing functions, innermost first (closures see the outer function's variables)
            scopes = sorted([s for s in syms if s["start"] <= line <= s["end"] and s["kind"] not in
                             ("class", "struct", "interface")], key=lambda s: s["end"] - s["start"])
        all_lines = data.decode("utf-8", "replace").splitlines()
        ranges = [(s["start"], s["end"]) for s in scopes[:3]] or [(max(1, line - 80), line)]
        v = re.escape(var)
        lead = r"(?<![\w$.])" if not attr else r"\b"
        for a_, b_ in ranges:
            text = "\n".join(all_lines[a_ - 1:b_])
            for rx in (rf"{lead}{v}\s*(?::\s*[\w$.<>\[\]]+)?\s*:?=\s*(?:new\s+|await\s+|&)?(?:[\w$]+\.)*([A-Z][\w$]*)\s*[({{]",
                       rf"{lead}{v}\s*:\s*(?:Optional\[)?([A-Z][\w$]*)\b",
                       rf"\b([A-Z][\w$]*)(?:<[^>]*>)?\s+{v}\s*[=;,)]",
                       rf"\bvar\s+{v}\s+\*?([A-Z][\w$]*)\b"):
                m = re.search(rx, text)
                if m:
                    return m.group(1)
            m = re.search(rf"{lead}{v}\s*(?::[^=\n]+)?=\s*(?:await\s+)?(?:[\w$.]+\.)?([a-z_$][\w$]*)\s*\(", text)
            if m:
                rt = self.return_type(m.group(1))
                if rt:
                    return rt
        return ""

    def return_type(self, func: str) -> str:
        """The class every project function/method named `func` says it returns, or ''."""
        if self._ret is None or self._ret[0] != self._files_sig_now():
            ret = defaultdict(set)
            for f in self.idx.files.values():
                for s in f["symbols"]:
                    sig = s.get("sig") or ""
                    m = re.search(r"->\s*[\"']?(?:Optional\[)?([A-Z][\w$]*)", sig) or \
                        re.search(r"\)\s*:\s*(?:Promise<)?([A-Z][\w$]*)", sig)
                    ret[s["name"]].add(m.group(1) if m else "")
            self._ret = (self._files_sig_now(), ret)
        types = self._ret[1].get(func, set())
        return next(iter(types)) if len(types) == 1 and "" not in types else ""

    def _files_sig_now(self):
        return (len(self.idx.files), sum(int(f["mtime"]) for f in self.idx.files.values()) if len(self.idx.files) < 20000 else 0)

    def _class_is(self, rel: str, cls_name: str, owner: str) -> bool | None:
        """Does class name `cls_name` used in rel mean the class `owner`? None when it is not a project class."""
        _, defs = self.binding(rel, cls_name)
        if not defs:  # not imported here (e.g. a declared return type): any project class with that name
            defs = [(r, s) for r, f in self.idx.files.items() for s in f["symbols"]
                    if s["name"] == cls_name and s["kind"] in ("class", "struct", "interface")]
        if not defs:
            return None
        return any(s["qual"] == owner or s["qual"].endswith("." + owner) or s["name"] == owner.split(".")[-1]
                   for _, s in defs)

    # -------------------------------------------------- references
    def references(self, target_rel: str, target: dict, candidates: list[str], all_defs: list[tuple[str, dict]],
                   limit: int = 300) -> list[dict]:
        """Every use of one definition, each with role and confidence. all_defs = every definition sharing the name."""
        name = target["name"]
        is_member = "." in target["qual"]
        owner = target["qual"].rsplit(".", 1)[0] if is_member else ""
        same_name_members = [d for d in all_defs if "." in d[1]["qual"]]
        unique = len(all_defs) == 1
        out = []
        tgt_key = (target_rel, target["start"])
        owner_sym = next((s for s in self.idx.files.get(target_rel, {}).get("symbols", []) if s["qual"] == owner), None)
        if owner_sym and owner_sym["kind"] not in ("class", "struct", "interface", "trait", "impl", "enum", "object",
                                                   "module", "namespace", "record", "protocol"):
            # a function defined inside another function: only that function's body can see it
            occs, _, _ = self.file(target_rel)
            for o in occs:
                if o.name == name and not o.recv and o.role not in ("def", "key", "import") and \
                        owner_sym["start"] <= o.line <= owner_sym["end"] and o.line != target["start"]:
                    enc = self.enclosing(target_rel, o.line)
                    out.append({"file": target_rel, "line": o.line, "start": o.start, "end": o.end, "role": o.role,
                                "conf": "exact", "in": enc["qual"] if enc else "", "name": o.name})
            return out[:limit]
        for rel in candidates:
            try:
                occs, imps, data = self.file(rel)
            except OSError:
                continue
            # local names this file uses for the target (aliases: `import {apply as ap}`)
            local_names, aliases = {name}, []
            for local, (mod, orig) in imps["names"].items():
                if orig == name and local != name:
                    local_names.add(local)
                    aliases.append(local)
            bound_cache = {}
            for o in occs:
                if o.name not in local_names or o.role == "key":
                    continue
                if (rel, o.line) == (target_rel, target["start"]) or (o.role == "def" and rel == target_rel and
                                                                       target["start"] <= o.line <= target["start"] + 3):
                    continue  # the definition itself
                conf = None
                if o.recv:  # a.b
                    recv = o.recv
                    if recv in SELF:
                        cls = self.enclosing_class(rel, o.line)
                        if is_member and rel == target_rel and cls == owner:
                            conf = "exact"
                        elif is_member and cls and cls == owner:
                            conf = "exact"
                        elif is_member:
                            conf = "likely" if len(same_name_members) <= 1 else "possible"
                    else:
                        ns = self.ns_target(rel, recv.split(".")[-1] if self.lang(rel) != "python" else recv)
                        if ns is None and "." in recv:
                            ns = self.ns_target(rel, recv)
                        if ns is not None:
                            hit = any((t, s["start"]) == tgt_key for f in ns for t, s in self.export_of(f, name))
                            conf = "exact" if hit else None
                            if not ns:
                                conf = None  # external package's member
                        elif is_member:
                            kind, defs = self.binding(rel, recv) if re.fullmatch(r"[\w$]+", recv) else ("unknown", [])
                            if defs and any(s["qual"] == owner or s["name"] == owner.split(".")[-1] for _, s in defs):
                                conf = "exact"  # Class.method
                            elif defs and any(s["kind"] in ("class", "struct", "interface", "module") for _, s in defs):
                                conf = None  # some other class's member
                            else:
                                ctor = re.match(r"^(?:new\s+)?(?:[\w$]+\.)*([A-Z][\w$]*)\s*\(", recv)
                                vt = ctor.group(1) if ctor else self.var_type(rel, o.line, recv, data)
                                same = self._class_is(rel, vt, owner) if vt else None
                                if same is True:
                                    conf = "exact"  # inv = Invoice(); inv.total()
                                elif same is False or (vt and same is None):
                                    conf = None  # an object of another (or a library) class
                                elif name in GENERIC_METHODS:
                                    conf = "possible"  # .wait() / .start() on an unknown object: too common to guess
                                else:
                                    conf = "likely" if len(same_name_members) <= 1 else "possible"
                        else:
                            conf = "possible" if unique else None  # x.f where f is a top-level function: rare
                else:
                    if o.role == "def" and not (o.name in imps["names"]):
                        continue  # a different local variable / parameter with the same name
                    if o.role == "import" and o.name == name and aliases and name not in imps["names"]:
                        # `import { name as alias }`: the original name in the import line
                        hit = any((t, s["start"]) == tgt_key for a in aliases for t, s in self.binding(rel, a)[1])
                        if hit:
                            enc = self.enclosing(rel, o.line)
                            out.append({"file": rel, "line": o.line, "start": o.start, "end": o.end, "role": "import",
                                        "conf": "exact", "in": enc["qual"] if enc else "", "name": o.name})
                        continue
                    if is_member:
                        # bare name inside the owning class (Python class attrs, Java/C# implicit this)
                        cls = self.enclosing_class(rel, o.line)
                        if cls == owner and self.lang(rel) != "python":
                            conf = "exact"
                        elif o.role == "import":
                            conf = None
                        else:
                            conf = None if self.lang(rel) == "python" else ("possible" if unique else None)
                    elif o.name in imps["reexp"] and o.role != "call":  # export { x } from './y'
                        mod, orig = imps["reexp"][o.name]
                        hit = any((t, s["start"]) == tgt_key for f in self.resolve_module(rel, mod)
                                  for t, s in self.export_of(f, orig))
                        conf = "exact" if hit else None
                        o = Occ((o.name, o.line, o.start, o.end, "import", ""))
                    else:
                        if o.name not in bound_cache:
                            bound_cache[o.name] = self.binding(rel, o.name)
                        kind, defs = bound_cache[o.name]
                        if defs:
                            conf = "exact" if any((t, s["start"]) == tgt_key for t, s in defs) else None
                        elif kind == "unknown":
                            lang = self.lang(rel)
                            module_file = bool(imps["names"] or imps["ns"] or imps["reexp"]) or \
                                re.search(rb"\b(export|module\.exports)\b", data[:200000]) is not None
                            if lang in ("python",) or (lang in ("javascript", "typescript", "tsx") and module_file):
                                conf = None  # a builtin, a global or a local variable
                            else:
                                conf = "likely" if unique else "possible"
                        else:
                            conf = None
                if conf:
                    enc = self.enclosing(rel, o.line)
                    out.append({"file": rel, "line": o.line, "start": o.start, "end": o.end, "role": o.role,
                                "conf": conf, "in": enc["qual"] if enc else "", "name": o.name})
                    if len(out) >= limit:
                        return out
            if rel.endswith(".py") and not is_member and b"__all__" in data:  # __all__ = ["name", …] exports it
                for m in re.finditer(rb"__all__\s*(?::[^=]*)?[+]?=\s*[\[(]([^\])]*)[\])]", data):
                    for q in re.finditer(rb"[\"']" + re.escape(name.encode()) + rb"[\"']", m.group(1)):
                        if any((t, s["start"]) == tgt_key for t, s in self.binding(rel, name)[1]):
                            st = m.start(1) + q.start() + 1
                            ln = data.count(b"\n", 0, st) + 1
                            out.append({"file": rel, "line": ln, "start": st, "end": st + len(name.encode()),
                                        "role": "export", "conf": "exact", "in": "", "name": name})
        return out

    # -------------------------------------------------- calls made by a symbol
    def callees(self, rel: str, sym: dict) -> list[dict]:
        occs, imps, _ = self.file(rel)
        out, seen = [], set()
        for o in occs:
            if o.role != "call" or not (sym["start"] <= o.line <= sym["end"]):
                continue
            key = (o.recv, o.name)
            if key in seen:
                continue
            seen.add(key)
            defs, how = [], ""
            if not o.recv:
                syms = self.idx.files[rel]["symbols"]
                quals = {s["qual"]: s for s in syms}
                nested = [s for s in syms if s["name"] == o.name and "." in s["qual"] and
                          (p := quals.get(s["qual"].rsplit(".", 1)[0])) and p["kind"] not in
                          ("class", "struct", "interface", "trait", "impl", "enum", "object", "module")
                          and p["start"] <= o.line <= p["end"]]
                if nested:
                    how, defs = "local", [(rel, nested[-1])]
                else:
                    how, defs = self.binding(rel, o.name)
            elif o.recv in SELF:
                cls = self.enclosing_class(rel, o.line)
                defs = [(rel, s) for s in self.idx.files[rel]["symbols"] if s["qual"] == f"{cls}.{o.name}"]
                how = "self"
            else:
                ns = self.ns_target(rel, o.recv)
                if ns:
                    defs = [d for f in ns for d in self.export_of(f, o.name)]
                    how = "import"
                elif ns is None and re.fullmatch(r"[\w$]+", o.recv):
                    k, cdefs = self.binding(rel, o.recv)
                    if not cdefs:
                        vt = self.var_type(rel, o.line, o.recv, self.file(rel)[2])
                        if vt:
                            k, cdefs = self.binding(rel, vt)
                    for t, c in cdefs:
                        defs += [(t, s) for s in self.idx.files.get(t, {}).get("symbols", []) if s["qual"] == f"{c['qual']}.{o.name}"]
                    how = k if defs else ""
            out.append({"name": (o.recv + "." if o.recv else "") + o.name, "line": o.line,
                        "defs": [(t, s["qual"], s["start"]) for t, s in defs if s], "how": how})
        return out


def _norm(p: str) -> str:
    parts = []
    for x in p.replace("\\", "/").split("/"):
        if x in ("", "."):
            continue
        if x == "..":
            if parts:
                parts.pop()
            continue
        parts.append(x)
    return "/".join(parts)


def _closest(rel: str, hits: list[str]) -> list[str]:
    """Prefer candidates sharing the longest folder prefix with rel."""
    here = rel.split("/")

    def common(h):
        n = 0
        for a, b in zip(here, h.split("/")):
            if a != b:
                break
            n += 1
        return -n
    return sorted(set(hits), key=lambda h: (common(h), len(h)))
