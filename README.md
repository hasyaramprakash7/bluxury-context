# cheap-context — use fewer Claude tokens without losing accuracy

Helpers that put **less** into Claude's context. They don't change how usage is counted; they make each turn smaller.
Free, offline, runs on your own machine.

| Piece | What it does | How it connects |
|---|---|---|
| `server.py` — **code map tools** (MCP) | A syntax-tree map of the project, so Claude asks for one function instead of reading whole files | MCP server, user scope (`claude mcp list` shows `cheap-context`) |
| `trim_hook.py` — **output trimmer** | Bash/PowerShell output between 6,000 and ~30,000 characters is cut to first lines + last lines + every error/warning line; the full output is saved to a log file | PostToolUse hook in `~/.claude/settings.json` (commands are never changed) |
| `/handoff` **skill** | Writes `HANDOFF.md` (goal, done, next steps, gotchas) so you can continue in a fresh, cheap session | `~/.claude/skills/handoff/SKILL.md` |
| **Memory files** | `~/.claude/CLAUDE.md` block with the token-saving rules; a short `CLAUDE.md` per project | Read automatically at session start |

## The MCP tools

| Tool | Use it for |
|---|---|
| `repo_map` | A ranked overview of the project (most-used classes/functions first, PageRank over who-uses-what), within a token budget; `focus` boosts one topic |
| `outline` | Every class/function of one file or folder with line numbers — instead of reading the file |
| `find_symbol` | The exact code of a function/class/method by name (`Class.method` works), with its line range |
| `find_references` | Where a name is used, and inside which function (text match, see limits) |
| `search_code` | Plain-English search: keywords (BM25) + local embeddings (Ollama `nomic-embed-text`) |
| `index_status` | Files, symbols, chunks, embedding progress |

The index updates itself when files change (only changed files are re-parsed). Add a `.cheapignore` (one glob per
line) to skip generated folders.

## Languages

Parsing uses [tree-sitter](https://tree-sitter.github.io/) through `tree-sitter-language-pack` (300+ grammars,
downloaded on first use), plus a general syntax-tree walk that catches definitions the pack misses.

- **Tested, functions/classes/methods found by name:** Python, JavaScript, TypeScript, React JSX/TSX, Next.js
  (pages, app router, API routes), Angular, Vue and Svelte (the `<script>` part), Go, Rust, Java, Kotlin, C#, C++,
  PHP, Ruby, Swift, Scala, Lua, Elixir, Dart (method range covers only the signature).
- **Indexed for search, no symbols:** SQL, HTML, CSS, JSON, YAML, Markdown, and any language without a grammar
  (split into line windows).
- **Not understood:** framework runtime wiring (which URL calls which view, dependency injection). For exact
  "who calls this" across overloaded names, an LSP-based tool such as Serena is more precise.

## Install

Needs Python 3.11+. Ollama with `nomic-embed-text` is optional (without it, search is keyword-only).
```
py -3.11 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
py -3.11 install.py                              # install / repair (safe to re-run); the MCP server uses .venv
py -3.11 install.py --project "<folder>"         # also add a starter CLAUDE.md to a project
py -3.11 install.py --index "<folder>"           # pre-build a project's index (1,175-file project: ~1–2 min)
py -3.11 uninstall.py                            # remove everything (add --index to delete indexes/logs)
```
Then start a **new** Claude Code session. Without the venv, the server falls back to Python's own `ast` (Python files
only) plus line windows for everything else.

Try a tool from the command line: `.venv\Scripts\python server.py --call find_symbol "{\"name\": \"main\"}"`

Measure the saving: `py -3.11 usage_report.py "<session .jsonl from ~/.claude/projects/...>"` prints where a
session's usage went.

Day to day:
- Type `/handoff` when a chat gets long, then start a new session in the same folder and say "continue".
- Add `# full` to a command when you really need its complete output.
- `CHEAP_CONTEXT_TRIM=0` turns the trimmer off; `CHEAP_CONTEXT_TRIM_CHARS` changes the 6,000 limit.
- `CHEAP_CONTEXT_OLLAMA`, `CHEAP_CONTEXT_EMBED_MODEL`, `CHEAP_CONTEXT_VEC_WEIGHT` tune the search.

## Where things live
- Indexes: `%LOCALAPPDATA%\cheap-context\<hash>.v2.json` (one per project)
- Full outputs of trimmed commands: `%LOCALAPPDATA%\cheap-context\logs\` (newest 200 kept)
- Settings backup made by the installer: `~/.claude/backups/settings.json.before-cheap-context-*`

## Measured results (29 Nov 2026, Windows 11 — run `bench.py` to reproduce on your own code)

Two real projects: a Python + React app (1,175 files, 12,120 chunks) and a JavaScript Cloudflare Worker (81 files).
Tokens = characters / 4, compared with reading the whole file that holds the answer.

| Test | v1 (search only) | **v2 (syntax tree)** |
|---|---|---|
| 60 auto questions (function comments, name removed) — found | 83% | **90%** (keyword-only 100%) |
| `find_symbol` by exact name — found | — | **97%** |
| Tokens per auto question | 3,155 vs 7,695 (59% fewer) | **1,175 vs 7,695 (85% fewer)** |
| 12 hand-written plain-English questions — found | 58% | **58%** (keyword-only 50%) |
| Tokens per hand-written question | 2,697 vs 6,277 (57% fewer) | **1,308 vs 6,277 (79% fewer)** |

Honest reading:
- **When Claude knows the name** (most edits), `find_symbol` / `outline` return exactly that function: 97% hit,
  a fraction of the file.
- **Vague questions** still miss about 4 in 10. When it misses, Claude falls back to Grep and Read and the search
  tokens are extra cost. In the auto test, keyword-only beat hybrid (the comment text is in the code, which favours
  keywords); on hand-written questions the embeddings helped.
- Not compared head-to-head with Serena or Claude Context yet — the savings above are against reading whole files.

**Output trimmer** on real commands

| Command | Result |
|---|---|
| repetitive log, 700 lines | 21,026 → 3,546 chars (**83% fewer**), all 8 error lines kept |
| `pytest -q` (with failures) | 6,545 → 5,316 chars (19% fewer), all 22 error lines kept |
| `pytest -v` / `npm run build` | 11–17% fewer |
| `pip list`, `git ls-files` (under 6,000 chars) | unchanged |
| `git log --stat` (30,000+ chars) | left to Claude Code, which already saves huge output to a file |

Most real outputs are either short (untouched) or huge (Claude Code already handles them). The trimmer helps in the
middle range, most with long repetitive logs. It never dropped an error line in these tests.

**Not measured yet:** the effect of `/handoff` + fresh sessions and of the CLAUDE.md memory on a full week of usage.
