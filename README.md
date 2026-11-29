# Luxury Context — the token saver for Claude Code

Puts **less** into Claude's context on every turn, without making Claude less accurate.
It doesn't change how usage is counted. It makes each turn smaller, and it makes long chats continue cheaply.
Free, offline, runs on your own machine.

| Piece | What it does | How it connects |
|---|---|---|
| **Code tools** (`server.py`, MCP) | A syntax-tree map of your project: Claude asks for one function, a file outline or a ranked project map instead of reading whole files | MCP server `luxury-context`, user scope |
| **Automatic handoff** (`handoff_hook.py`) | Before every compact (auto or `/compact`) and when a chat ends, the hard facts of the chat are saved: your requests, the task list, files changed, commits, open errors, plus Claude's compact summary. After a compact and in every new chat in the same folder, Claude gets them back, so nothing has to be repeated | Hooks: PreCompact, PostCompact, SessionStart, SessionEnd |
| **Earlier auto-compact** | Compacts at 80% full instead of near 100%, so long chats stop re-reading a huge history on every turn | `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE` in `~/.claude/settings.json` (`--compact-at N` to change) |
| **Output trimmer** (`trim_hook.py`) | Bash/PowerShell output between 6,000 and ~30,000 characters is cut to the first and last lines plus every error/warning line. The full output is saved to a log file | PostToolUse hook (commands are never changed) |
| `/handoff` **skill** | A hand-written `HANDOFF.md` when you want one | `~/.claude/skills/handoff/` |
| **Memory block** | Short token-saving rules in `~/.claude/CLAUDE.md` | Read at session start |

## The MCP tools

| Tool | Use it for |
|---|---|
| `repo_map` | Ranked overview of the project (most-used code first, PageRank over who-uses-what) within a token budget; `focus` ranks around a topic |
| `outline` | Every class, function, method and top-level constant of a file, with line ranges and signatures (no bodies). For a folder: one line per file |
| `find_symbol` | The exact code of a function, class, method or constant by name (`Class.method` works) |
| `find_references` | Every **real** use of one definition: follows imports, aliases (`import {a as b}`), re-exports (`index.ts`), namespace imports (`U.format`), `self`/`this`, and simple types (`x = Foo()`, `-> Foo`). Skips comments, strings, object keys and other things that share the name. `engine="lsp"` asks a language server instead |
| `call_graph` | What a function calls (each resolved to `file:line`) and who calls it, up to 3 levels |
| `rename_symbol` | Rename a definition and its real uses across files. Preview first, `apply=true` writes; refuses changes that break syntax |
| `replace_symbol` / `insert_code` | Rewrite a whole function/class, or add code next to one, without reading the file first (syntax-checked) |
| `search_code` | Plain-English search: keywords (BM25) + local embeddings (Ollama `nomic-embed-text`) |
| `index_status` | Files, symbols, chunks, embedding progress |

`outline` also has `names_only=true` (just names grouped by class: the smallest overview).

### How it understands code (`semantic.py`)

The syntax tree of every file gives each identifier a role (definition, import, call, type, use, object key), never
counting comments or strings. Imports are read per language (Python, JS/TS, Go, Java/Kotlin/Scala, Rust) and resolved
to project files, so a name is linked to the definition it really means. Every reference gets a confidence:
**exact** (proved through definitions and imports), **likely** (only one definition in the project fits), or
**possible** (hidden unless you ask). Optional exact mode: with pyright, typescript-language-server, gopls,
rust-analyzer, clangd … on PATH (or `LUXURY_CONTEXT_LSP_PYTHON` / `LUXURY_CONTEXT_LSP_TS` …), `engine="lsp"` uses
the language server, kept running between calls.

The index updates itself when files change; only changed files are re-parsed. Add a `.luxuryignore` file (one glob
per line) to skip generated folders. Data lives in `~/.luxury-context` (set `LUXURY_CONTEXT_HOME` to move it), never
inside your project.

## Languages

Parsing uses [tree-sitter](https://tree-sitter.github.io/) through `tree-sitter-language-pack` (300+ grammars,
downloaded on first use), plus a general syntax-tree walk that catches definitions the pack misses.

- **Tested, found by name:** Python, JavaScript, TypeScript, React JSX/TSX, Next.js (pages, app router, API routes),
  Angular, Vue and Svelte (the `<script>` part), Go, Rust, Java, Kotlin, C#, C++, PHP, Ruby, Swift, Scala, Lua,
  Elixir, Dart (method range covers only the signature).
- **Top-level constants** (config objects, tables, flags): JS/TS, Python, Go, Rust, Ruby, PHP, C/C++ `#define`,
  Swift/Kotlin/Scala/Dart.
- **Indexed for search, no symbols:** SQL, HTML, CSS, JSON, YAML, Markdown, and any language without a grammar.
- **Not understood:** framework runtime wiring (which URL calls which view, dependency injection).

## Install

Needs Python 3.10+ on your PATH (`python3`, `python` or `py`). Ollama with `nomic-embed-text` is optional; without
it, search is keyword-only.

### Option A: Claude Code plugin (one line, every system)

Inside Claude Code:
```
/plugin install luxury-context --marketplace hasyaramprakash7/mcp
```
(older Claude Code: `/plugin marketplace add hasyaramprakash7/mcp`, then `/plugin install luxury-context@luxury-context`)

That's all. The first session builds a private Python environment for it in the plugin's data folder (about 10–60
seconds, once); if the code tools show as not connected in that very first session, run `/mcp` → reconnect or start
a new session. You get the code tools, the automatic handoff, the output trimmer and `/luxury-context:handoff`.
Uninstall with `/plugin uninstall luxury-context`. Hooks run through Git Bash on Windows (which Claude Code uses).

Optional, earlier auto-compact (a plugin can't change this setting for you): add
`"env": {"CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": "80"}` to `~/.claude/settings.json`.

### Option B: installer script (also adds the auto-compact setting and the `CLAUDE.md` rules)

Use A **or** B, not both (both would run every hook twice).

Windows:
```
py -3.11 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
py -3.11 install.py
```
macOS / Linux:
```
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
python3 install.py
```
Then start a **new** Claude Code session. Re-running the installer is safe (it also upgrades an older
`cheap-context` install and moves its indexes).

Options: `install.py --compact-at 75` (or `0` for Claude's default), `--project "<folder>"` (starter `CLAUDE.md`),
`--index "<folder>"` (pre-build an index). `uninstall.py` removes everything (`--index` also deletes the data folder).

Check it works: `.venv/Scripts/python -m unittest discover -s tests -v` (21 tests: every tool over real MCP stdio,
references through imports/aliases/re-exports, rename, call graph, the handoff cycle, the trimmer). The same tests run on GitHub for Windows, macOS and Linux.

Switches: `LUXURY_CONTEXT_HANDOFF=0` (handoff off), `LUXURY_CONTEXT_HANDOFF_DAYS` (how old a handoff may be and still
be offered to a new chat, default 3), `LUXURY_CONTEXT_TRIM=0` (trimmer off), `# full` at the end of a command (that
command untrimmed), `LUXURY_CONTEXT_OLLAMA`, `LUXURY_CONTEXT_EMBED_MODEL`, `LUXURY_CONTEXT_VEC_WEIGHT`.

## How the automatic handoff works

```
long chat ──► context 80% full ──► PreCompact hook: facts saved from the chat record (no model, no tokens)
                                    │
                                    ▼
                              Claude Code compacts ──► PostCompact hook: Claude's summary saved next to the facts
                                    │
                                    ▼
                              SessionStart(compact): Claude gets the facts back
                                    (exact files, commits, task list — things summaries blur)

close the chat ──► SessionEnd hook: handoff saved
new chat in the same folder ──► SessionStart(startup): Claude gets the latest handoff and can continue
```
Handoffs are kept per folder in `~/.luxury-context/handoffs/<hash>/` (`latest.md` + the newest 30 in `history/`). A new chat gets the newest one in full plus a one-line list of the other recent chats in that folder, so "the project we did before" can be any of them. Work done on another project from this folder (files changed elsewhere) is also saved under that project's folder.
Claude Code can't open a new chat window by itself; the compact continues in the same window, which gives the same
result.

## Measured results (30 Nov 2026, Windows 11)

Two real projects: a Python + React app (1,174 files, 116 of them code) and a JavaScript Cloudflare Worker (78 files).
Tokens = characters / 4. Everything here can be re-run on your own code with `bench.py`, `bench_vs.py` and `bench_refs.py`.

### Head-to-head with Serena 2.1.0

Both servers were called over real MCP stdio, the way Claude Code calls them, with default settings, on the same
copies of the projects and the same 80 functions (40 per project). Serena used its language servers (pyright and
typescript-language-server), with both languages enabled and the same files visible.

#### Who uses this function? (`bench_refs.py`, v4)

Scored against an **answer key from real language servers** (pyright for Python, typescript-language-server for
JS/TS) with every file that mentions the name opened. 80 functions and methods, 292 real references. "Perfect" =
exactly the key, nothing missing, nothing extra.

| | Correct places | Places found | Perfect answers | Time per call |
|---|---|---|---|---|
| luxury-context v3 (text match) | 15–79% | 99–100% | 52/80 | 3–10 ms |
| **luxury-context v4 (syntax + imports)** | **99–100%** | **94–100%** | **76/80** | 49–170 ms |
| Serena 2.1.0 (language servers) | 100% | 20–88% | 51/80 | 225–354 ms |

Per project: Worker (JS) v4 40/40 perfect, Serena 14/40; app (Python + React) v4 36/40, Serena 37/40.

Honest reading:
- **On the Python app, Serena is still slightly more exact** (37 vs 36 perfect; it never reports a wrong place).
  It has a real type checker; ours infers simple types only (`x = Foo()`, `-> Foo`, `self.x = Foo()`). Our misses
  there: methods called on objects whose type only a type checker knows (a method name defined in two classes,
  called on a value returned through a library), and very common method names (`.wait()`, `.start()`) on objects of unknown type,
  which we deliberately don't guess.
- **On the JavaScript Worker, Serena found only 1 in 5 uses.** That project has no `jsconfig.json`, and Serena's
  TypeScript server then searches the open file only. Ours reads the imports itself, so it doesn't need one.
- `find_references(engine="lsp")` gives you the language server's exact answer too, whenever one is installed.

#### Everything else (`bench_vs.py`)

| | luxury-context v4 | Serena |
|---|---|---|
| **Find a function by name**: found | **80/80 (100%)** | **80/80 (100%)** |
| tokens per answer (Worker / app) | **109 / 377** | 154 / 440 |
| time per call (Worker / app) | **28 / 127 ms** | 135 / 242 ms |
| **File overview**: target listed | **79/80 (99%)** | 74/80 (93%) |
| tokens, detailed overview with line numbers (Worker / app) | 521 / 248 | — |
| tokens, names-only overview (Worker / app) | 304 / **93** | **250 / 92** |
| **Who uses it**: tokens / time per call (Worker / app) | 129 / 109 tokens, **74 / 190 ms** | 67 / 288 tokens, 481 / 771 ms |
| Start-up (Worker / app) | **0.3 / 0.9 s** | 2.9 / 5.1 s |
| Call graph (calls + callers, resolved) | ✅ `call_graph` | ❌ (references only) |
| Rename / replace / insert by symbol | ✅ (syntax-checked) | ✅ |
| Plain-English search | ✅ `search_code` | ❌ none (regex only) |
| Project map | ✅ `repo_map` | ❌ |
| Setup | pip install, no language servers | one language server per language (Node, uv, pyright …) |

Honest reading:
- **Lookups by name are a tie on accuracy.** luxury-context is 15–30% cheaper per answer and 2–5× faster.
- **Overviews:** the new `names_only=true` overview is as small as Serena's on the app (93 vs 92 tokens) and 20%
  bigger on the Worker (it also lists functions nested inside functions). The default overview adds line ranges
  and parameters, so Claude can Read the exact lines next without another lookup.
- During setup, Serena needed `uv`, a working uv-managed Python and network access for its language servers. On this
  machine that took several fixes behind an HTTPS-inspecting antivirus. luxury-context needs one `pip install`.

### Search and token savings (`bench.py`)

The answer sits in a known function. "Found" means the returned chunks contain it. Baseline: reading the whole file
that holds it.

| Test | v1 | v2 | **v3 (this version)** |
|---|---|---|---|
| 60 auto questions (function comments, name removed): found | 83% | 90% | **100%** |
| `find_symbol` by exact name: found | — | 97% | **98%** |
| tokens per auto question (whole file: 7,695) | 3,155 | 1,175 | 1,656 (**78% fewer**) |
| 12 hand-written plain-English questions: found | 58% | 58% | **67%** (keyword-only 50%) |
| tokens per hand-written question (whole file: 6,277) | 2,697 | 1,308 | 1,508 (**76% fewer**) |

What changed in v3: word endings now match consistently ("applied" = "apply"); chunks holding more of the question's
rare words rank higher; adaptive fusion trusts keywords when they clearly match and meaning search when they don't;
the meaning-search weight was chosen from a stable range (0.25–0.5 all score the same), not a lucky single point; and
one bad chunk no longer switches meaning search off for a whole project.

Honest reading:
- v3 returns about 40% more tokens per answer than v2, because it prefers fuller chunks. It never misses on the auto
  set, though. v2 missed 1 in 10, and each miss sends Claude back to reading the file (about 7,700 tokens). Counting
  misses, v3 costs less per question (about 1,660 against about 1,950).
- Vague hand-written questions still miss 1 in 3. Then Claude falls back to Grep and Read, so that search was extra
  cost. Use `find_symbol` or `outline` whenever the name or file is known; they are exact.
- The 12 hand-written questions are a small set, so take the 67% as a rough figure.

### Output trimmer on real commands

| Command | Result |
|---|---|
| repetitive log, 700 lines | 21,026 → 3,546 chars (**83% fewer**), all 8 error lines kept |
| `pytest -q` (with failures) | 6,545 → 5,316 chars (19% fewer), all 22 error lines kept |
| `pytest -v` / `npm run build` | 11–17% fewer |
| short output (< 6,000 chars) | unchanged |
| huge output (30,000+ chars) | left to Claude Code, which already saves it to a file |

### Automatic handoff

Tested with real Claude Code hook calls: `SessionEnd` saved a handoff, and a brand-new chat in the same folder
received it as context at start-up. The compact cycle (PreCompact → PostCompact → SessionStart) is covered by the
test suite, using the exact hook inputs Claude Code sends. Saving costs no tokens; it reads the chat record. A new chat
receives about 500–2,500 tokens of handoff, against re-explaining the task by hand.

**Not measured yet:** the effect on a full week of usage. `usage_report.py "<session .jsonl>"` measures where a
session's usage went, so you can compare before and after on your own sessions.

## License

MIT (see `LICENSE`). Free to use, change and share; keep the copyright notice.
