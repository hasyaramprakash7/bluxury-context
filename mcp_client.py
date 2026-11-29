"""Tiny MCP stdio client, used by bench_vs.py to call any MCP server exactly the way Claude Code does."""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time


class MCPClient:
    def __init__(self, cmd: list[str], cwd: str | None = None, env: dict | None = None, timeout: float = 600):
        self.timeout = timeout
        self.p = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, env={**os.environ, **(env or {})})
        self._id = 0
        self._replies: dict[int, dict] = {}
        self._cv = threading.Condition()
        threading.Thread(target=self._reader, daemon=True).start()
        self.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                    "clientInfo": {"name": "bench", "version": "1"}})
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _reader(self):
        for line in self.p.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if "id" in msg and ("result" in msg or "error" in msg):
                with self._cv:
                    self._replies[msg["id"]] = msg
                    self._cv.notify_all()

    def _send(self, msg):
        self.p.stdin.write((json.dumps(msg) + "\n").encode())
        self.p.stdin.flush()

    def request(self, method, params=None):
        self._id += 1
        i = self._id
        self._send({"jsonrpc": "2.0", "id": i, "method": method, "params": params or {}})
        end = time.time() + self.timeout
        with self._cv:
            while i not in self._replies:
                if not self._cv.wait(timeout=max(0.1, end - time.time())) and time.time() > end:
                    raise TimeoutError(method)
        msg = self._replies.pop(i)
        if "error" in msg:
            raise RuntimeError(msg["error"])
        return msg["result"]

    def tools(self):
        return self.request("tools/list")["tools"]

    def call(self, name, args) -> str:
        res = self.request("tools/call", {"name": name, "arguments": args})
        return "\n".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")

    def close(self):
        try:
            self.p.stdin.close()
            self.p.terminate()
            self.p.wait(10)
        except Exception:
            self.p.kill()
