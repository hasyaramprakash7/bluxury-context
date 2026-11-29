# cheap-context — use fewer Claude tokens without losing accuracy

Helpers that put **less** into Claude's context. They don't change how usage is counted; they make each turn smaller.

| Piece | What it does | How it connects |
|---|---|---|
| `server.py` — **search_code** tool | Hybrid search (keywords + local embeddings via Ollama `nomic-embed-text`) returns the few relevant chunks with `file:line` instead of whole files | MCP server, user scope (`claude mcp list` shows `cheap-context`) |
| `trim_hook.py` — **output trimmer** | Bash/PowerShell output between 6,000 and ~30,000 characters is cut to first lines + last lines + every error/warning line; the full output is saved to a log file | PostToolUse hook in `~/.claude/settings.json` (commands are never changed) |
| `/handoff` **skill** | Writes `HANDOFF.md` (goal, done, next steps, gotchas) so you can continue in a fresh, cheap session | `~/.claude/skills/handoff/SKILL.md` |
| **Memory files** | `~/.claude/CLAUDE.md` block with the token-saving rules; a short `CLAUDE.md` per project | Read automatically at session start |

Standard library Python only — nothing to pip install. Needs Python 3.11 (`py -3.11`) and, for meaning search, Ollama
with `nomic-embed-text` (without Ollama it falls back to keyword search).

## Use
```
py -3.11 install.py                              # install / repair (safe to re-run)
py -3.11 install.py --project "<folder>"         # also add a starter CLAUDE.md to a project
py -3.11 install.py --index "<folder>"           # pre-build a project's search index (1,100-file project: ~2 min)
py -3.11 uninstall.py                            # remove everything (add --index to delete indexes/logs)
```
Then start a **new** Claude Code session.

Measure the saving: `py -3.11 usage_report.py "<session .jsonl from ~/.claude/projects/...>"` prints where a
session's usage went (baseline before this toolkit: one 459-turn session ≈ 15.5M effective units).

Day to day:
- Type `/handoff` when a chat gets long, then start a new session in the same folder and say "continue".
- Add `# full` to a command when you really need its complete output.
- `CHEAP_CONTEXT_TRIM=0` turns the trimmer off; `CHEAP_CONTEXT_TRIM_CHARS` changes the 6,000 limit.

## Where things live
- Search indexes: `%LOCALAPPDATA%\cheap-context\<hash>.json` (one per project; ≈ 80 MB for 10,000 chunks)
- Full outputs of trimmed commands: `%LOCALAPPDATA%\cheap-context\logs\` (newest 200 kept)
- Settings backup made by the installer: `~/.claude/backups/settings.json.before-cheap-context-*`

## Measured results (29 Nov 2026, Windows 11, run `bench.py` to reproduce on your own code)

Two real projects: a Python + React app (1,164 files, 10,265 chunks) and a JavaScript Cloudflare Worker (76 files).

**search_code** (6 results, default settings)

| Test | Found the right code | Keyword-only | Tokens returned vs reading the whole file |
|---|---|---|---|
| 60 auto questions (function comments, name removed) | **83%** | 88% | 3,155 vs 7,695 per question (**59% fewer**) |
| 12 hand-written plain-English questions | **58%** | 50% | 2,697 vs 6,277 per question (**57% fewer**) |

Honest reading: it finds the right place most of the time, not always. When it misses, Claude falls back to Grep
and Read, so the miss costs the search tokens on top. Counting misses, the expected saving is about **40%** on the
auto questions and about **15%** on hand-written ones. Biggest win: large files (the Worker project's files average
13,000 tokens). Search takes 30–250 ms after the index is loaded; indexing ~1,100 files took 2 minutes the first time.

**Output trimmer** on real commands

| Command | Result |
|---|---|
| repetitive log, 700 lines | 21,026 → 3,546 chars (**83% fewer**), all 8 error lines kept |
| `pytest -q` (with failures) | 6,545 → 5,316 chars (19% fewer), all 22 error lines kept |
| `pytest -v` / `npm run build` | 11–17% fewer |
| `pip list`, `git ls-files` (under 6,000 chars) | unchanged |
| `git log --stat` (30,000+ chars) | left to Claude Code, which already saves huge output to a file |

Honest reading: most real outputs are either short (untouched) or huge (Claude Code already handles them). The
trimmer helps in the middle range, most with long repetitive logs. It never dropped an error line in these tests.

**Not measured yet:** the effect of `/handoff` + fresh sessions and of the CLAUDE.md memory on a full week of usage.
`usage_report.py` is there to measure that on your own sessions.
