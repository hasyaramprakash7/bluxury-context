"""End-to-end tests: a small multi-language project, every MCP tool over real stdio, and both hooks.

  .venv/Scripts/python -m unittest discover -s tests -v      (Windows)
  .venv/bin/python -m unittest discover -s tests -v          (macOS / Linux)

Uses a temporary BLUXURY_CONTEXT_HOME, so your real indexes and handoffs are never touched.
Ollama is not needed (embeddings are switched off here; search runs keyword-only).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
HOME = tempfile.mkdtemp(prefix="bluxury-home-")
os.environ["BLUXURY_CONTEXT_HOME"] = HOME
os.environ["BLUXURY_CONTEXT_OLLAMA"] = "http://127.0.0.1:9"  # nothing listens there: keyword-only search
os.environ.pop("CLAUDE_PROJECT_DIR", None)  # the tests may run inside Claude Code
sys.path.insert(0, str(HERE))
from mcp_client import MCPClient  # noqa: E402

FILES = {
    "billing/invoice.py": '''"""Invoices."""
TAX_RATES = {"IN": 0.18, "US": 0.07}


class Invoice:
    def __init__(self, lines):
        self.lines = lines

    def total_with_tax(self, country):
        """Sum of the lines plus the country's sales tax."""
        subtotal = sum(self.lines)
        return subtotal * (1 + TAX_RATES[country])


def send_reminder(invoice, email):
    # emails the customer when an invoice is overdue
    return f"to {email}: {invoice.total_with_tax('IN')}"
''',
    "web/cart.js": '''// Shopping cart for the web shop.
export const MAX_ITEMS = 50;

/** Adds an item to the cart, refusing more than MAX_ITEMS. */
export function addItem(cart, item) {
  if (cart.length >= MAX_ITEMS) throw new Error('cart full');
  return [...cart, item];
}

export const cartTotal = (cart) => cart.reduce((sum, it) => sum + it.price, 0);
''',
    "web/App.tsx": '''import { addItem, cartTotal } from './cart';

export default function App({ items }: { items: number[] }) {
  const total = cartTotal(items);
  return <div onClick={() => addItem(items, 1)}>{total}</div>;
}
''',
    "svc/main.go": '''package main

const DefaultPort = 8080

// Server serves the shop API.
type Server struct{ port int }

func (s *Server) Start() error {
	return nil
}
''',
    "README.md": "# Shop\nA tiny shop used by the bluxury-context tests.\n",
}


class Tools(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(tempfile.mkdtemp(prefix="bluxury-proj-"))
        for rel, text in FILES.items():
            p = cls.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, "utf-8")
        cls.c = MCPClient([sys.executable, str(HERE / "server.py")], cwd=str(cls.root),
                          env={"BLUXURY_CONTEXT_ROOT": str(cls.root)})

    @classmethod
    def tearDownClass(cls):
        cls.c.close()

    def test_tools_listed(self):
        names = {t["name"] for t in self.c.tools()}
        self.assertTrue({"repo_map", "outline", "find_symbol", "find_references", "search_code", "index_status"} <= names)

    def test_find_symbol_function_method_constant(self):
        out = self.c.call("find_symbol", {"name": "total_with_tax"})
        self.assertIn("billing/invoice.py", out)
        self.assertIn("return subtotal * (1 + TAX_RATES[country])", out)
        self.assertIn("Invoice.total_with_tax", self.c.call("find_symbol", {"name": "Invoice.total_with_tax"}))
        self.assertIn('"IN": 0.18', self.c.call("find_symbol", {"name": "TAX_RATES"}))
        self.assertIn("MAX_ITEMS = 50", self.c.call("find_symbol", {"name": "MAX_ITEMS"}))
        self.assertIn("reduce", self.c.call("find_symbol", {"name": "cartTotal"}))
        self.assertIn("No symbol", self.c.call("find_symbol", {"name": "doesNotExist"}))

    def test_languages(self):
        try:
            import tree_sitter_language_pack  # noqa: F401
        except ImportError:
            self.skipTest("tree-sitter-language-pack not installed: only Python is parsed")
        self.assertIn("addItem", self.c.call("outline", {"path": "web/cart.js"}))
        self.assertIn("App", self.c.call("outline", {"path": "web/App.tsx"}))
        go = self.c.call("outline", {"path": "svc/main.go"})
        self.assertIn("Start", go)
        self.assertIn("DefaultPort", go)

    def test_outline_has_lines_and_no_bodies(self):
        out = self.c.call("outline", {"path": "billing/invoice.py"})
        self.assertRegex(out, r"\d+-\d+ class Invoice")
        self.assertNotIn("subtotal =", out)

    def test_references(self):
        out = self.c.call("find_references", {"name": "cartTotal"})
        self.assertIn("web/App.tsx", out)

    def test_search_plain_english(self):
        out = self.c.call("search_code", {"query": "email the customer about an overdue invoice"})
        self.assertIn("send_reminder", out.split("\n\n")[0])

    def test_repo_map(self):
        out = self.c.call("repo_map", {})
        self.assertIn("billing/invoice.py", out)

    def test_savings_are_recorded_and_reported(self):
        self.c.call("find_symbol", {"name": "send_reminder"})
        stats = [json.loads(x) for x in (Path(HOME) / "stats.jsonl").read_text("utf-8").splitlines()]
        last = [s for s in stats if s["tool"] == "find_symbol"][-1]
        self.assertGreater(last["instead"], last["used"])  # the whole file would have been bigger
        r = subprocess.run([sys.executable, str(HERE / "savings_report.py")], capture_output=True, text=True,
                           env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertIn("Counted savings", r.stdout)

    def test_index_updates_when_file_changes(self):
        p = self.root / "billing" / "refunds.py"
        p.write_text("def refund_order(order_id):\n    return order_id\n", "utf-8")
        self.assertIn("billing/refunds.py", self.c.call("find_symbol", {"name": "refund_order"}))
        p.unlink()
        self.assertIn("No symbol", self.c.call("find_symbol", {"name": "refund_order"}))


SEM_FILES = {
    "billing/invoice.py": '''def apply(total, rate):
    """Apply a discount."""
    return total * rate


class Invoice:
    def total(self):
        return self.apply_tax(apply(10, 2))

    def apply_tax(self, x):
        return x


class Other:
    def apply_tax(self):
        return 0


def report(rows):
    def fmt(r):
        return str(r)
    return [fmt(r) for r in rows]
''',
    "billing/__init__.py": "from .invoice import apply, Invoice\n",
    "shop/cart.py": '''from billing.invoice import apply as ap
from billing import Invoice


def checkout(cart):
    # apply the discount
    msg = "apply"
    cart.apply()
    inv = Invoice()
    inv.apply_tax(1)
    return ap(cart, 0.9)
''',
    "shop/other.py": "def apply():\n    return 1\n\n\ndef run():\n    return apply()\n",
    "web/util.js": "export function format(x) {\n  return String(x);\n}\n",
    "web/index.js": "export { format } from './util';\n",
    "web/app.js": "import { format as fmt } from './index';\n// format here\nconst s = 'format';\n"
                  "export function show(o) {\n  o.format();\n  return fmt(1);\n}\nconst cfg = { format: 1 };\n",
    "web/ns.js": "import * as U from './util';\nexport const two = () => U.format(2);\n",
    "web/other.js": "function format() { return 0 }\nformat();\n",
}


def has_tree_sitter() -> bool:
    try:
        import tree_sitter_language_pack  # noqa: F401
        return True
    except ImportError:
        return False


class Understanding(unittest.TestCase):
    """find_references / call_graph / rename know which definition a name means (v4)."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="bluxury-sem-"))
        for rel, text in SEM_FILES.items():
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, "utf-8")
        self.c = MCPClient([sys.executable, str(HERE / "server.py")], cwd=str(self.root),
                           env={"BLUXURY_CONTEXT_ROOT": str(self.root)})

    def tearDown(self):
        self.c.close()

    def lines(self, out: str, rel: str) -> set[int]:
        """Line numbers listed under one file in a find_references answer."""
        got, cur = set(), None
        for line in out.splitlines():
            if not line.startswith(" "):
                cur = line.strip()
            elif cur == rel:
                got.add(int(line.split()[0]))
        return got

    def test_python_references_follow_imports_and_aliases(self):
        out = self.c.call("find_references", {"name": "apply", "path": "billing/invoice.py"})
        self.assertEqual(self.lines(out, "shop/cart.py"), {1, 11})  # alias import + ap(…), not comment/string/cart.apply
        self.assertEqual(self.lines(out, "billing/__init__.py"), {1})
        self.assertEqual(self.lines(out, "billing/invoice.py"), {8})
        self.assertNotIn("shop/other.py", out)  # a different function with the same name

    def test_method_references_use_local_types(self):
        out = self.c.call("find_references", {"name": "Invoice.apply_tax"})
        self.assertEqual(self.lines(out, "shop/cart.py"), {10})  # inv = Invoice(); inv.apply_tax(1)
        self.assertEqual(self.lines(out, "billing/invoice.py"), {8})  # self.apply_tax inside Invoice

    def test_nested_function(self):
        out = self.c.call("find_references", {"name": "report.fmt"})
        self.assertEqual(self.lines(out, "billing/invoice.py"), {22})

    def test_call_graph(self):
        out = self.c.call("call_graph", {"name": "checkout"})
        self.assertIn("ap → billing/invoice.py:1 apply", out)
        self.assertIn("inv.apply_tax → billing/invoice.py:10 Invoice.apply_tax", out)
        callers = self.c.call("call_graph", {"name": "apply", "path": "billing/invoice.py", "direction": "callers"})
        self.assertIn("shop/cart.py:11 checkout", callers)
        self.assertIn("Invoice.total", callers)

    def test_rename_python(self):
        prev = self.c.call("rename_symbol", {"name": "apply", "path": "billing/invoice.py", "new_name": "apply_discount"})
        self.assertIn("preview only", prev)
        self.assertNotIn("apply_discount", (self.root / "shop/cart.py").read_text("utf-8"))
        self.c.call("rename_symbol", {"name": "apply", "path": "billing/invoice.py", "new_name": "apply_discount",
                                      "apply": True})
        cart = (self.root / "shop/cart.py").read_text("utf-8")
        self.assertIn("from billing.invoice import apply_discount as ap", cart)
        self.assertIn("cart.apply()", cart)  # unrelated object left alone
        self.assertIn("# apply the discount", cart)
        self.assertIn("apply_discount, Invoice", (self.root / "billing/__init__.py").read_text("utf-8"))
        self.assertIn("return apply()", (self.root / "shop/other.py").read_text("utf-8"))

    def test_replace_and_insert(self):
        bad = self.c.call("replace_symbol", {"name": "run", "code": "def run(:\n    return 2"})
        self.assertIn("Not written", bad)
        self.assertIn("Replaced run", self.c.call("replace_symbol", {"name": "run", "code": "def run():\n    return 2"}))
        self.c.call("insert_code", {"name": "run", "code": "def extra():\n    return run()"})
        text = (self.root / "shop/other.py").read_text("utf-8")
        self.assertIn("def run():\n    return 2\n", text)
        self.assertIn("def extra():", text)

    def test_outline_names_only(self):
        out = self.c.call("outline", {"path": "billing/invoice.py", "names_only": True})
        self.assertIn("class Invoice: total, apply_tax", out)
        self.assertNotIn("return", out)

    def test_javascript_reexports_aliases_namespaces(self):
        if not has_tree_sitter():
            self.skipTest("tree-sitter-language-pack not installed")
        out = self.c.call("find_references", {"name": "format", "path": "web/util.js"})
        self.assertEqual(self.lines(out, "web/app.js"), {1, 6})  # not the comment, string, o.format() or the key
        self.assertEqual(self.lines(out, "web/index.js"), {1})
        self.assertEqual(self.lines(out, "web/ns.js"), {2})
        self.assertNotIn("web/other.js", out)
        self.c.call("rename_symbol", {"name": "format", "path": "web/util.js", "new_name": "formatValue", "apply": True})
        self.assertTrue((self.root / "web/app.js").read_text("utf-8").startswith("import { formatValue as fmt }"))
        self.assertIn("U.formatValue(2)", (self.root / "web/ns.js").read_text("utf-8"))
        self.assertIn("function format()", (self.root / "web/other.js").read_text("utf-8"))


def run_hook(script: str, data: dict, env: dict | None = None) -> str:
    r = subprocess.run([sys.executable, str(HERE / script)], input=json.dumps(data).encode(), capture_output=True,
                       env={**os.environ, **(env or {})})
    assert r.returncode == 0, r.stderr.decode()
    return r.stdout.decode()


class Hooks(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="bluxury-hook-"))
        self.cwd = str(self.dir / "proj")
        self.transcript = self.dir / "t.jsonl"
        recs = [
            {"type": "user", "message": {"role": "user", "content": "Build the invoice module please"}},
            {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": "1", "name": "Write", "input": {"file_path": self.cwd + "/invoice.py"}},
                {"type": "tool_use", "id": "2", "name": "Bash", "input": {"command": "git commit -m x"}}]}},
            {"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "2", "content": "[main abc1234] Add invoice module"}]}},
            {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "text", "text": "Invoice module done; tests next."}]}},
        ]
        self.transcript.write_text("\n".join(json.dumps(r) for r in recs), "utf-8")

    def ev(self, **kw):
        return run_hook("handoff_hook.py", {"session_id": "s1", "cwd": self.cwd, "transcript_path": str(self.transcript),
                                            **kw})

    def test_compact_cycle_and_new_chat(self):
        self.ev(hook_event_name="PreCompact", trigger="auto")
        self.ev(hook_event_name="PostCompact", trigger="auto", compact_summary="SUMMARY-XYZ")
        after = json.loads(self.ev(hook_event_name="SessionStart", source="compact"))
        ctx = after["hookSpecificOutput"]["additionalContext"]
        self.assertIn("invoice.py", ctx)
        self.assertIn("abc1234 Add invoice module", ctx)
        self.assertNotIn("SUMMARY-XYZ", ctx)  # already in Claude's context after a compact
        new = json.loads(self.ev(hook_event_name="SessionStart", source="startup"))["hookSpecificOutput"]["additionalContext"]
        self.assertIn("SUMMARY-XYZ", new)
        self.assertIn("Build the invoice module", new)
        self.assertEqual(self.ev(hook_event_name="SessionStart", source="resume"), "")

    def test_earlier_chats_listed_and_other_project_saved(self):
        self.ev(hook_event_name="SessionEnd")
        other = self.dir / "otherproj"
        (other / ".git").mkdir(parents=True)
        recs = [{"type": "user", "message": {"role": "user", "content": "Work on the other project"}},
                {"type": "assistant", "message": {"role": "assistant", "content": [
                    {"type": "tool_use", "id": "1", "name": "Edit", "input": {"file_path": str(other / "lib.py")}}]}}]
        t2 = self.dir / "t2.jsonl"
        t2.write_text("\n".join(json.dumps(r) for r in recs), "utf-8")
        run_hook("handoff_hook.py", {"session_id": "s2", "cwd": self.cwd, "transcript_path": str(t2),
                                     "hook_event_name": "SessionEnd"})
        new = json.loads(self.ev(hook_event_name="SessionStart", source="startup", session_id="s3"))
        ctx = new["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Work on the other project", ctx.split("## Earlier chats")[0])  # newest in full
        self.assertIn("Build the invoice module", ctx.split("## Earlier chats")[1])  # older one listed
        there = json.loads(run_hook("handoff_hook.py", {"hook_event_name": "SessionStart", "source": "startup",
                                                        "session_id": "s4", "cwd": str(other)}))
        self.assertIn("Work on the other project", there["hookSpecificOutput"]["additionalContext"])

    def test_plugin_rules_only_without_claude_md_block(self):
        home = self.dir / "home"
        (home / ".claude").mkdir(parents=True)
        env = {"CLAUDE_PLUGIN_ROOT": str(HERE), "HOME": str(home), "USERPROFILE": str(home)}
        out = run_hook("handoff_hook.py", {"hook_event_name": "SessionStart", "source": "startup",
                                           "session_id": "p1", "cwd": str(self.dir / "empty")}, env)
        self.assertIn("find_symbol", json.loads(out)["hookSpecificOutput"]["additionalContext"])
        (home / ".claude" / "CLAUDE.md").write_text("<!-- bluxury-context:start -->\nrules\n", "utf-8")
        self.assertEqual(run_hook("handoff_hook.py", {"hook_event_name": "SessionStart", "source": "startup",
                                                      "session_id": "p2", "cwd": str(self.dir / "empty")}, env), "")
        self.assertEqual(run_hook("handoff_hook.py", {"hook_event_name": "SessionStart", "source": "startup",
                                                      "session_id": "p3", "cwd": str(self.dir / "empty")}), "")

    def test_session_end_saves(self):
        self.ev(hook_event_name="SessionEnd", reason="exit")
        new = json.loads(self.ev(hook_event_name="SessionStart", source="startup"))["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Invoice module done", new)

    def test_off_switch_and_subagents(self):
        self.ev(hook_event_name="SessionEnd")
        self.assertEqual(run_hook("handoff_hook.py", {"hook_event_name": "SessionStart", "source": "startup",
                                                      "cwd": self.cwd}, {"BLUXURY_CONTEXT_HANDOFF": "0"}), "")
        self.assertEqual(self.ev(hook_event_name="SessionStart", source="startup", agent_id="sub1"), "")

    def test_trimmer_keeps_errors(self):
        out = "\n".join([f"compiling module {i} ok" for i in range(900)] + ["ERROR: disk full"] +
                        [f"tail {i}" for i in range(100)])  # ~25,000 characters: over the 6,000 limit
        data = {"tool_name": "Bash", "tool_input": {"command": "make build"},
                "tool_response": {"stdout": out, "stderr": "", "interrupted": False, "isImage": False}}
        new = json.loads(run_hook("trim_hook.py", data))["hookSpecificOutput"]["updatedToolOutput"]
        self.assertLess(len(new["stdout"]), len(out) / 2)
        self.assertIn("ERROR: disk full", new["stdout"])
        self.assertIn("tail 99", new["stdout"])
        data["tool_input"]["command"] = "cat big.log"  # deliberate reads are never trimmed
        self.assertEqual(run_hook("trim_hook.py", data), "")


if __name__ == "__main__":
    unittest.main()
