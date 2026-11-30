"""Starts the bluxury-context MCP server for the Claude Code plugin, installing its packages on first use.

  python launch.py            run the MCP server (stdio)
  python launch.py --install  create the private environment now (what the first start does in the background)
  python launch.py --setup    the same, waiting for it, plus a <data>/venv/bin/python path on every system

Uses only the standard library. The packages (tree-sitter for 300+ languages) go into a private virtual
environment in the plugin's data folder ($CLAUDE_PLUGIN_DATA, else ~/.bluxury-context/runtime), never into your
system Python. Until that environment is ready, the server runs right away with what Python has built in
(Python files fully understood, other languages searched as text), so Claude Code never waits on an install.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("CLAUDE_PLUGIN_DATA") or Path.home() / ".bluxury-context" / "runtime")
VENV = DATA / "venv"
REQ = HERE / "requirements.txt"
TAG = hashlib.sha1(REQ.read_bytes()).hexdigest()[:12] if REQ.exists() else "none"
READY = DATA / f"ready-{TAG}"
LOCK = DATA / "installing.lock"


def venv_python() -> Path:
    return VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def install() -> int:
    DATA.mkdir(parents=True, exist_ok=True)
    try:  # one installer at a time; a stale lock (crashed install) expires after 20 minutes
        if LOCK.exists() and time.time() - LOCK.stat().st_mtime < 1200:
            return 0
        LOCK.write_text(str(os.getpid()))
    except OSError:
        return 1
    log = open(DATA / "install.log", "a", encoding="utf-8")
    try:
        if not venv_python().exists():
            subprocess.run([sys.executable, "-m", "venv", str(VENV)], check=True, stdout=log, stderr=log)
        # pip uses the system's certificate store (truststore) on Python 3.10+ with pip 24.2+
        subprocess.run([str(venv_python()), "-m", "pip", "install", "--disable-pip-version-check", "-q", "-U", "pip"],
                       stdout=log, stderr=log)
        subprocess.run([str(venv_python()), "-m", "pip", "install", "--disable-pip-version-check", "-q",
                        "-r", str(REQ)], check=True, stdout=log, stderr=log)
        for old in DATA.glob("ready-*"):
            old.unlink(missing_ok=True)
        READY.write_text(time.strftime("%Y-%m-%d %H:%M:%S"))
        return 0
    except Exception as exc:  # noqa: BLE001  the server keeps working without the extras
        print(f"install failed: {exc}", file=log)
        return 1
    finally:
        log.close()
        LOCK.unlink(missing_ok=True)


def start_background_install():
    kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if os.name == "nt":
        kw["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    try:
        subprocess.Popen([sys.executable, str(HERE / "launch.py"), "--install"], **kw)
    except OSError:
        pass


def setup() -> int:
    """For the plugin's SessionStart hook: make sure the private environment exists, and give it the same
    interpreter path on every system (<data>/venv/bin/python), so one .mcp.json works on Windows, macOS and Linux."""
    if not (READY.exists() and venv_python().exists()):
        for _ in range(240):  # another session may be installing right now: wait for it (up to 4 minutes)
            if not LOCK.exists() or time.time() - LOCK.stat().st_mtime > 1200:
                break
            time.sleep(1)
        if not READY.exists():
            install()
    if os.name == "nt" and venv_python().exists():
        shim = VENV / "bin" / "python.exe"
        try:
            if not shim.exists() or shim.stat().st_size != venv_python().stat().st_size:
                shim.parent.mkdir(exist_ok=True)
                shutil.copy2(venv_python(), shim)  # the venv launcher finds pyvenv.cfg one folder up: works here too
        except OSError:
            pass
    return 0


def main():
    if "--install" in sys.argv:
        sys.exit(install())
    if "--setup" in sys.argv:
        sys.exit(setup())
    if sys.version_info < (3, 10):
        sys.stderr.write("bluxury-context needs Python 3.10 or newer\n")
        sys.exit(1)
    py = venv_python()
    if READY.exists() and py.exists():
        python = str(py)
    else:
        python = sys.executable
        start_background_install()
    server = str(HERE / "server.py")
    if os.name == "nt":  # execv on Windows breaks stdio pipes: run as a child and pass the exit code on
        sys.exit(subprocess.call([python, server]))
    os.execv(python, [python, server])


if __name__ == "__main__":
    main()
