"""Where bluxury-context keeps its data: $BLUXURY_CONTEXT_HOME, else ~/.bluxury-context.

The first run after the rename from luxury-context moves an existing ~/.luxury-context there, so indexes, handoffs,
logs and the savings record carry over.
"""
from __future__ import annotations

import os
from pathlib import Path


def store() -> Path:
    env = os.environ.get("BLUXURY_CONTEXT_HOME")
    if env:
        return Path(env)
    new = Path.home() / ".bluxury-context"
    old = Path.home() / ".luxury-context"
    if not new.exists() and old.is_dir():
        try:
            old.rename(new)
        except OSError:  # in use right now: keep reading the old folder this time
            return old
    return new
