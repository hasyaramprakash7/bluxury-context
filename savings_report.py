"""How many tokens bluxury-context really saved you, from your own use (not a benchmark).

  python savings_report.py                 everything recorded so far
  python savings_report.py --days 7        the last 7 days
  python savings_report.py --project app   only projects whose folder contains "app"

Every tool call and every trimmed command adds one line to ~/.bluxury-context/stats.jsonl (only sizes: no code, no
command output). A saving is counted only where it is clear what Claude would have done otherwise:
  find_symbol / outline   reading the whole file(s) instead
  search_code             reading the top result's file instead
  trimmed output          the full output instead
  read / code guide       the whole file or listing instead (later looks at parts of it cost extra, not subtracted)
The other tools (find_references, call_graph, repo_map, rename …) are counted as calls but claim no saving, so the
total is a floor, not a guess. Tokens = characters / 4. BLUXURY_CONTEXT_STATS=0 stops recording.
"""
from __future__ import annotations

import json
import os
import sys
import time
from collections import defaultdict
from pathlib import Path

import home  # noqa: E402

STORE = home.store()


def main(argv):
    days = float(argv[argv.index("--days") + 1]) if "--days" in argv else None
    project = argv[argv.index("--project") + 1].lower() if "--project" in argv else ""
    f = STORE / "stats.jsonl"
    if not f.exists():
        print("Nothing recorded yet: use Claude Code with bluxury-context for a while, then run this again.")
        return
    since = time.time() - days * 86400 if days else 0
    rows = []
    for line in f.read_text("utf-8", errors="replace").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("t", 0) >= since and project in str(r.get("cwd", "")).lower():
            rows.append(r)
    if not rows:
        print("No calls recorded for that period/project.")
        return
    by = defaultdict(lambda: [0, 0, 0, 0])  # calls, used, instead, calls with a counted saving
    for r in rows:
        b = by[r["tool"]]
        b[0] += 1
        b[1] += r.get("used", 0)
        if r.get("instead"):
            b[2] += r["instead"]
            b[3] += 1
    first = time.strftime("%d %b %Y", time.localtime(min(r["t"] for r in rows)))
    print(f"bluxury-context savings since {first}" + (f" (project: {project})" if project else ""))
    print(f"\n  {'':16}{'calls':>7}{'tokens used':>14}{'instead':>12}{'saved':>10}")
    tot_used = tot_inst = notes = 0
    for tool, (n, used, inst, counted) in sorted(by.items(), key=lambda x: -x[1][0]):
        used_c = sum(r["used"] for r in rows if r["tool"] == tool and r.get("instead"))
        saved = (inst - used_c) // 4
        tot_used += used_c
        tot_inst += inst
        if tool == "handoff":
            notes = used
        print(f"  {tool:16}{n:>7}{used // 4:>14,}{(inst // 4 if counted else 0):>12,}"
              f"{(f'{saved:,}' if counted else '-'):>10}")
    saved = (tot_inst - tot_used) // 4
    pct = (1 - tot_used / tot_inst) if tot_inst else 0
    print(f"\n  Counted savings: {saved:,} tokens ({pct:.0%} less than reading/printing it all).")
    if notes:
        print(f"  Handoff notes added: {notes // 4:,} tokens. Net: {saved - notes // 4:,} tokens.")
    print("  Each saved token also stays out of every later message of that chat, so the real effect on usage is "
          "larger;\n  calls without a clear alternative (references, call graph, map, rename) are not counted.")


if __name__ == "__main__":
    main(sys.argv[1:])
