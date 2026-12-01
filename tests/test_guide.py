"""4.4: handoff that belongs to the project, outline-first reads, the reminder, trimming rules, flexible tool paths."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
os.environ.setdefault("BLUXURY_CONTEXT_HOME", tempfile.mkdtemp(prefix="bluxury-home-"))
os.environ["BLUXURY_CONTEXT_OLLAMA"] = "http://127.0.0.1:9"  # nothing listens there: keyword-only search
os.environ.pop("CLAUDE_PROJECT_DIR", None)  # the tests may run inside Claude Code
sys.path.insert(0, str(HERE))
from mcp_client import MCPClient  # noqa: E402


def run_hook(script: str, data: dict, env: dict | None = None) -> str:
    r = subprocess.run([sys.executable, str(HERE / script)], input=json.dumps(data).encode(), capture_output=True,
                       env={**os.environ, **(env or {})})
    assert r.returncode == 0, r.stderr.decode()
    return r.stdout.decode()


def context_of(out: str) -> str:
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""


class Handoff(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="bluxury-hand-")).resolve()
        self.proj = self.dir / "proj"
        self.sub = self.proj / "worker"
        self.sub.mkdir(parents=True)

    def transcript(self, recs) -> str:
        t = self.dir / f"t{len(list(self.dir.glob('*.jsonl')))}.jsonl"
        t.write_text("\n".join(json.dumps(r) for r in recs), "utf-8")
        return str(t)

    def recs(self, **first):
        return [{"type": "user", "message": {"role": "user", "content": "Build the invoice module please"}, **first},
                {"type": "assistant", "message": {"role": "assistant", "content": [
                    {"type": "tool_use", "id": "1", "name": "Write", "input": {"file_path": str(self.proj / "invoice.py")}},
                    {"type": "text", "text": "Invoice module done; tests next."}]}}]

    def ev(self, transcript="", env=None, **kw):
        return run_hook("handoff_hook.py", {"session_id": "s1", "cwd": str(self.proj), "transcript_path": transcript, **kw}, env)

    def start(self, session="new", env=None):
        return context_of(self.ev(hook_event_name="SessionStart", source="startup", session_id=session, env=env))

    def test_survives_cd(self):
        t = self.transcript(self.recs(cwd=str(self.proj)))
        self.ev(t, hook_event_name="SessionEnd", cwd=str(self.sub))  # the shell had moved into worker/
        self.assertIn("Build the invoice module", self.start())

    def test_project_dir_variable_wins(self):
        self.ev(self.transcript(self.recs()), {"CLAUDE_PROJECT_DIR": str(self.proj)}, hook_event_name="SessionEnd", cwd=str(self.sub))
        self.assertIn("Build the invoice module", self.start(env={"CLAUDE_PROJECT_DIR": str(self.proj)}))

    def test_older_subfolder_handoff_is_found(self):
        self.ev(self.transcript(self.recs()), hook_event_name="SessionEnd", cwd=str(self.sub))  # keyed like older versions
        self.assertIn("Build the invoice module", self.start())
        other = self.dir / "elsewhere"
        other.mkdir()
        self.assertEqual(self.ev(hook_event_name="SessionStart", source="startup", session_id="x", cwd=str(other)), "")

    def test_summary_thinking_dropped_and_hi_does_not_hide_work(self):
        t = self.transcript(self.recs())
        self.ev(t, hook_event_name="PreCompact")
        self.ev(t, hook_event_name="PostCompact",
                compact_summary="<analysis>" + "blah " * 2000 + "</analysis><summary>KEEP-ME</summary>")
        hi = self.transcript([{"type": "user", "message": {"role": "user", "content": "hi"}}])
        self.ev(hi, hook_event_name="SessionEnd", session_id="hi")
        ctx = self.start()
        self.assertIn("KEEP-ME", ctx)
        self.assertNotIn("blah blah", ctx)

    def test_compact_note_is_short(self):
        recs = self.recs()
        recs[0]["message"]["content"] = "long request " * 400
        self.ev(self.transcript(recs), hook_event_name="PreCompact")
        ctx = context_of(self.ev(hook_event_name="SessionStart", source="compact"))
        self.assertIn("invoice.py", ctx)
        self.assertLess(len(ctx), 2100)
        self.assertNotIn("Invoice module done", ctx)  # the summary already has the last message

    def test_files_changed_by_commands_are_noticed(self):
        (self.proj / "patched.py").write_text("x = 1")
        self.ev(self.transcript(self.recs(timestamp="2020-01-01T00:00:00.000Z")), hook_event_name="SessionEnd")
        self.assertIn("patched.py (by a command)", self.start())


class Guide(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="bluxury-guide-")).resolve()
        body = "".join(f"def handler_{i}(request):\n" + "    value = request.compute('something')\n" * 8 for i in range(60))
        self.text = body
        self.big = self.dir / "big.py"
        self.big.write_text(body)
        self.session = self.dir.name

    def read(self, session="", env=None, **inp):
        return run_hook("guide_hook.py", {"session_id": self.session + session, "cwd": str(self.dir), "tool_name": "Read",
                                          "tool_input": inp}, env)

    def bash(self, cmd, out, session="", env=None):
        r = run_hook("trim_hook.py", {"session_id": self.session + session, "cwd": str(self.dir), "tool_name": "Bash",
                                      "tool_input": {"command": cmd},
                                      "tool_response": {"stdout": out, "stderr": "", "interrupted": False, "isImage": False}}, env)
        return json.loads(r)["hookSpecificOutput"] if r else {}

    def test_big_whole_read_gives_outline_once(self):
        out = json.loads(self.read(file_path=str(self.big)))["hookSpecificOutput"]
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("handler_59(request)", out["permissionDecisionReason"])
        self.assertLess(len(out["permissionDecisionReason"]), len(self.text) / 3)
        self.assertEqual(self.read(file_path=str(self.big)), "")  # asking again works

    def test_other_reads_are_never_touched(self):
        (self.dir / "small.py").write_text("x = 1\n")
        (self.dir / "big.md").write_text("text\n" * 9000)
        self.assertEqual(self.read("a", file_path=str(self.big), offset=10, limit=20), "")
        self.assertEqual(self.read("b", file_path=str(self.big), env={"BLUXURY_CONTEXT_GUIDE": "0"}), "")
        self.assertEqual(self.read("c", file_path=str(self.dir / "small.py")), "")
        self.assertEqual(self.read("d", file_path=str(self.dir / "big.md")), "")
        self.assertEqual(self.read("e", file_path=str(self.dir / "missing.py")), "")

    def test_code_dump_becomes_outline_once(self):
        new = self.bash("cat big.py", self.text)["updatedToolOutput"]["stdout"]
        self.assertIn("handler_59(request)", new)
        self.assertLess(len(new), len(self.text) * 0.6)
        log = re.search(r"Complete output: (.+?) —", new).group(1)
        self.assertIn(self.text[-200:], Path(log).read_text("utf-8"))
        self.assertEqual(self.bash("cat big.py", self.text), {})  # the same command again: in full

    def test_precise_looks_and_processing_are_left_alone(self):
        self.assertEqual(self.bash("sed -n 1,140p big.py; sed -n 200,330p big.py", self.text, "a"), {})
        self.assertEqual(self.bash("cat big.py | python x.py", "ok\n" * 100, "b"), {})
        self.assertEqual(self.bash("cat big.py  # full", self.text, "c"), {})
        self.assertEqual(self.bash("cat big.py", self.text, "d", {"BLUXURY_CONTEXT_GUIDE": "0"}), {})

    def test_wide_range_after_cd(self):
        sub = self.dir / "sub"
        sub.mkdir()
        (sub / "app.py").write_text(self.text)
        new = self.bash(f"cd '{sub.as_posix()}' && sed -n 1,500p app.py | cut -c1-200", self.text)
        self.assertIn("handler_40(request)", new["updatedToolOutput"]["stdout"])

    def test_guidance_backs_off(self):
        for i in range(3):
            (self.dir / f"b{i}.py").write_text(self.text)
            for _ in range(2):
                self.bash(f"cat b{i}.py", self.text)
        self.assertEqual(self.bash("cat big.py", self.text), {})

    def test_reminder_after_many_plain_lookups(self):
        notes = [self.bash(f"grep -n foo{i} big.py", "1: x").get("additionalContext", "") for i in range(40)]
        self.assertIn("find_symbol", notes[7])
        self.assertEqual(sum(bool(n) for n in notes), 3)

    def test_trim_rules(self):
        long = "\n".join(f"line {i} of the output" for i in range(700))
        self.assertIn("updatedToolOutput", self.bash("npm test | tail -900", long))  # a filter is not a read
        self.assertIn("updatedToolOutput", self.bash("cat notes.txt; npm test", long))  # mixed and very long
        self.assertEqual(self.bash("cat notes.txt | head -900", long), {})
        hits = "\n".join(f"src/a{i}.txt:{i}: " + "x" * 600 + f" end{i}" for i in range(40))
        new = self.bash("grep -n x notes", hits)["updatedToolOutput"]["stdout"]
        self.assertTrue(all(f"src/a{i}.txt:{i}:" in new for i in range(40)))  # every hit stays, only shortened


try:
    import tree_sitter_language_pack  # noqa: F401
    HAS_TS = True
except ImportError:
    HAS_TS = False


class Tools(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(tempfile.mkdtemp(prefix="bluxury-tools-")).resolve()
        for rel, text in {"web/cart.js": "export function addItem(cart, item) {\n  if (!item) throw new Error('cart full');\n  return cart;\n}\n",
                          "bill/invoice.py": "def send_reminder(invoice):\n    # emails the customer\n    return invoice\n",
                          "tests/test_cart.py": "def test_everything():\n    x = 1\n    y = 2\n    return x + y\n"}.items():
            p = cls.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, "utf-8")
        cls.c = MCPClient([sys.executable, str(HERE / "server.py")], cwd=str(cls.root), env={"BLUXURY_CONTEXT_ROOT": str(cls.root)})

    @classmethod
    def tearDownClass(cls):
        cls.c.close()

    def test_everyday_tools_load_without_a_search_step(self):
        always = {t["name"] for t in self.c.tools() if (t.get("_meta") or {}).get("anthropic/alwaysLoad")}
        self.assertEqual(always, {"outline", "find_symbol", "find_references", "search_code"})

    @unittest.skipUnless(HAS_TS, "JavaScript needs tree-sitter")
    def test_several_at_once(self):
        out = self.c.call("find_symbol", {"name": "addItem, send_reminder"})
        self.assertTrue("cart full" in out and "emails the customer" in out, out)
        out = self.c.call("outline", {"path": "web/cart.js, bill/invoice.py"})
        self.assertTrue("addItem" in out and "send_reminder" in out, out)

    @unittest.skipUnless(HAS_TS, "JavaScript needs tree-sitter")
    def test_flexible_paths(self):
        for path in (str(self.root / "web" / "cart.js"), "cart.js", "./web/cart.js"):
            self.assertIn("addItem", self.c.call("outline", {"path": path}), path)
        other = Path(tempfile.mkdtemp(prefix="bluxury-other-"))
        (other / "package.json").write_text("{}")
        (other / "lib.py").write_text("def far_away():\n    return 1\n")
        self.assertIn("far_away", self.c.call("outline", {"path": str(other / "lib.py")}))

    @unittest.skipUnless(HAS_TS, "JavaScript needs tree-sitter")
    def test_map_puts_the_project_before_its_tests(self):
        out = self.c.call("repo_map", {})
        self.assertLess(out.index("web/cart.js"), out.index("tests/test_cart.py"))


if __name__ == "__main__":
    unittest.main()
