---
name: handoff
description: Save where this session stopped into HANDOFF.md so a fresh, cheap session can continue the work. Use when the user types /handoff, or wants a hand-written handoff with decisions and gotchas (the automatic one already saves requests, files, commits and the task list).
---

(bluxury-context already saves an automatic handoff before every compact and when a chat ends. This skill adds the
things only you can judge: decisions, preferences and gotchas.)

Write `HANDOFF.md` in the root of the project being worked on (replace any older one). Keep it under 60 lines —
it is read at the start of the next session, so every line costs tokens there. Write only facts the next session
cannot get cheaply from the code or `git log`.

Use exactly these sections:

```
# Handoff — <date, time>
## Goal
<what the user wants overall, 1–3 lines, in their words where possible>
## Done
- <finished items, with file paths; commit hashes if committed>
## In progress / next steps
1. <the very next concrete step, with file:line if relevant>
## Decisions and user preferences
- <choices made and why; things the user asked for or rejected>
## Gotchas
- <traps already hit: commands that fail, ports, env quirks, things not to touch>
## How to run / test
- <exact commands>
```

Then:
1. If the project has a `CLAUDE.md`, make sure it contains the line
   "If `HANDOFF.md` exists here, read it first." (add it if missing).
2. Tell the user, in two lines: the handoff is saved at <path>, and they can now start a new session in the same
   folder and say "continue" — the new session will pick up from HANDOFF.md.

Do not commit HANDOFF.md unless the user asks.
