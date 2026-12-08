"""4.5: smaller screenshots and shorter browser output (browser_hook.py)."""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
os.environ.setdefault("BLUXURY_CONTEXT_HOME", tempfile.mkdtemp(prefix="bluxury-home-"))


def hook(data: dict, env: dict | None = None) -> dict:
    r = subprocess.run([sys.executable, str(HERE / "browser_hook.py")], input=json.dumps(data).encode(),
                       capture_output=True, env={**os.environ, **(env or {})})
    assert r.returncode == 0, r.stderr.decode()
    return json.loads(r.stdout)["hookSpecificOutput"] if r.stdout.strip() else {}


CHROME = "mcp__claude-in-chrome__computer"
BUILTIN = "mcp__Claude_Browser__computer"


class Screenshots(unittest.TestCase):
    def pre(self, tool, inp, env=None):
        return hook({"hook_event_name": "PreToolUse", "session_id": "p", "tool_name": tool, "tool_input": inp}, env)

    def test_plain_screenshot_is_scaled(self):
        for tool in (CHROME, BUILTIN, "mcp__remote-devices__Claude_Browser__computer"):
            out = self.pre(tool, {"action": "screenshot", "tabId": 7})
            self.assertEqual(out["updatedInput"], {"action": "screenshot", "tabId": 7, "scale": 0.6}, tool)
            self.assertNotIn("permissionDecision", out)  # never approves anything on the user's behalf

    def test_what_is_asked_for_stays(self):
        for inp in ({"action": "screenshot", "scale": 1}, {"action": "screenshot", "scale": 0.3},
                    {"action": "zoom", "region": [0, 0, 9, 9]}, {"action": "left_click", "coordinate": [1, 2]},
                    {"action": "screenshot", "save_to_disk": True}):
            self.assertEqual(self.pre(CHROME, inp), {}, inp)
        self.assertEqual(self.pre(CHROME, {"action": "screenshot"}, {"BLUXURY_CONTEXT_SHOT_SCALE": "1"}), {})
        self.assertEqual(self.pre(CHROME, {"action": "screenshot"}, {"BLUXURY_CONTEXT_BROWSER": "0"}), {})
        self.assertEqual(self.pre("mcp__computer-use__screenshot", {"action": "screenshot"}), {})
        self.assertEqual(self.pre("mcp__other__computer", {"action": "screenshot"}), {})

    def test_batch(self):
        acts = [{"name": "navigate", "input": {"url": "https://example.com"}},
                {"name": "computer", "input": {"action": "screenshot"}},
                {"name": "computer", "input": {"action": "screenshot", "scale": 0.9}}]
        out = self.pre("mcp__claude-in-chrome__browser_batch", {"actions": acts})["updatedInput"]["actions"]
        self.assertEqual(out[0], acts[0])
        self.assertEqual(out[1]["input"]["scale"], 0.6)
        self.assertEqual(out[2]["input"]["scale"], 0.9)


class Output(unittest.TestCase):
    def post(self, blocks, session="o", tool="mcp__claude-in-chrome__get_page_text"):
        return hook({"hook_event_name": "PostToolUse", "session_id": session, "tool_name": tool,
                     "tool_input": {"tabId": 1}, "tool_response": blocks})

    def test_long_page_text_keeps_start_end_and_errors(self):
        text = "\n".join([f"paragraph {i} of the page" for i in range(900)] + ["Error: payment failed"] +
                         [f"footer {i}" for i in range(60)])
        out = self.post([{"type": "text", "text": text}], "long")["updatedToolOutput"]
        new = out[0]["text"]
        self.assertLess(len(new), len(text) / 2)
        for must in ("paragraph 0 ", "Error: payment failed", "footer 59", "complete output saved to"):
            self.assertIn(must, new)

    def test_short_output_and_images_untouched(self):
        img = {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "QUJD" * 1000}}
        self.assertEqual(self.post([{"type": "text", "text": "Clicked."}, img], "short"), {})

    def test_repeats_become_a_note(self):
        text = "row of the table\n" * 200
        self.assertEqual(self.post([{"type": "text", "text": text}], "rep"), {})
        out = self.post([{"type": "text", "text": text}], "rep")["updatedToolOutput"]
        self.assertIn("same 3,400 characters", out[0]["text"])
        shot = {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                            "data": base64.b64encode(os.urandom(3000)).decode()}}
        self.assertEqual(self.post([shot], "rep", CHROME), {})
        out = self.post([{"type": "text", "text": "Took screenshot"}, shot], "rep", CHROME)["updatedToolOutput"]
        self.assertEqual(out[0]["text"], "Took screenshot")
        self.assertIn("has not changed", out[1]["text"])
        self.assertEqual(self.post([{"type": "text", "text": text}], "other session"), {})

    def test_accessibility_tree_hint(self):
        tree = "\n".join(f'button "Item {i}" [ref_{i}]' for i in range(900))
        new = self.post([{"type": "text", "text": tree}], "tree", "mcp__Claude_Browser__read_page")["updatedToolOutput"]
        self.assertIn("use find", new[0]["text"])

    def test_other_tools_ignored(self):
        r = hook({"hook_event_name": "PostToolUse", "session_id": "x", "tool_name": "Bash",
                  "tool_response": [{"type": "text", "text": "x" * 50000}]})
        self.assertEqual(r, {})


if __name__ == "__main__":
    unittest.main()
