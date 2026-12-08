<p align="center"><img src=".claude-plugin/icon.png" width="128" alt="BLuxury Context logo"></p>

# BLuxury Context

**The token saver for Claude Code.** Claude reads only the code it needs, understands how your project fits
together, and long chats continue without losing the thread.

[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Tests](https://github.com/hasyaramprakash7/bluxury-context/actions/workflows/test.yml/badge.svg)](https://github.com/hasyaramprakash7/bluxury-context/actions/workflows/test.yml)
![Claude Code plugin](https://img.shields.io/badge/Claude%20Code-plugin-d97757)
![Windows · macOS · Linux](https://img.shields.io/badge/Windows%20%C2%B7%20macOS%20%C2%B7%20Linux-supported-blue)

```
/plugin install bluxury-context --marketplace hasyaramprakash7/bluxury-context
```

Free and open source (MIT). Runs entirely on your own machine: no account, no API key, no code sent anywhere.

## At a glance

| | |
|---|---|
| **78% fewer tokens** per code question answered with the tools (benchmark) | one function instead of the whole file (1,656 vs 7,695 tokens) |
| **76 of 80** "who uses this?" answers exactly right | Serena: 51 of 80, plain text search: 52 of 80 (answer key: real language servers) |
| **2–5× faster** lookups than Serena | 28–127 ms per lookup, starts in under 1 second |
| **83% smaller** long command output | every error and warning line kept |
| **Nothing lost at a compact** | requests, task list, files, commits and errors saved automatically and given back |

## Why it's useful

Every message you send makes Claude re-read the whole conversation so far. What fills it up fastest is code:
whole files read to find one function, long test and build logs, and the same explanations repeated after a
compact or in a new chat. That's where your usage limit goes.

BLuxury Context cuts all four:

And it makes sure the tools get used: tools nobody calls save nothing, so the everyday ones are loaded from the start, a
whole-file read or a long listing of code comes back as an outline first (asking again always gives the full
text), and Claude gets a short reminder, at most 3 per chat, when it drifts back to plain grep and cat.

1. **Code tools that understand your project.** Instead of reading a 900-line file, Claude asks for the one
   function it needs, an outline of the file, or a map of the project. It can see who really calls a function
   (following imports, not just matching words), trace a flow through several files, and rename or rewrite a
   function by name, without reading the file first.
2. **Automatic handoff.** Before every compact and when a chat ends, the hard facts of the chat are saved: what
   you asked for, the task list, files changed, commits, open errors. After the compact, and in your next chat
   in the same folder, Claude gets them back. No "where were we?", no re-explaining.
3. **Smaller browser output.** Screenshots Claude takes without asking for a size come back at 0.6 scale (about a
   third of the tokens; clicks still land where they should). Long page text, element trees and logs keep their
   start, end and error lines, and an exact repeat of an earlier result becomes a one-line note.
4. **Trimmed command output.** Long, repetitive output (logs, test runs, builds) is cut to its start, its end and
   every error and warning line. The full output is saved to a file in case Claude needs it.

You don't change how you work. You talk to Claude as usual; it picks these tools by itself.

## Install

You need Claude Code and Python 3.10 or newer (`python3`, `python` or `py` on your PATH).

### Option A: plugin (recommended)

Inside Claude Code:
```
/plugin install bluxury-context --marketplace hasyaramprakash7/bluxury-context
```
On Claude Code older than 2.1.275, use two steps instead:
```
/plugin marketplace add hasyaramprakash7/bluxury-context
/plugin install bluxury-context@bluxury-context
```
The first session sets up a private Python environment for the plugin (10–60 seconds, once, never touching your
system Python). If the code tools show as not connected in that very first session, run `/mcp` and reconnect, or
start a new session.

Claude is told about the tools at the start of every chat (a short note of about 100 tokens), so it uses them
without you asking.

Optional: make long chats compact a little earlier (at 80% instead of near 100%), which keeps every message
smaller. A plugin can't change this setting for you; add it to `~/.claude/settings.json`:
```json
"env": { "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": "80" }
```

### Option B: installer script

This also sets the earlier auto-compact and adds short token-saving rules to `~/.claude/CLAUDE.md`. Use A **or**
B, not both (both would run every hook twice).

```
git clone https://github.com/hasyaramprakash7/bluxury-context
cd bluxury-context
```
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
Then start a new Claude Code session. Options: `--compact-at 75` (or `0` for Claude's default),
`--project "<folder>"` (adds a starter `CLAUDE.md`), `--index "<folder>"` (builds the index ahead of time).
Re-running is safe. `uninstall.py` removes everything (`--index` also deletes the saved indexes).

### Optional extras

- **Meaning search:** install [Ollama](https://ollama.com) and run `ollama pull nomic-embed-text`. Without it,
  plain-English search uses keywords only.
- **Exact type-checker mode:** with pyright, typescript-language-server, gopls, rust-analyzer or clangd installed,
  `find_references` can ask them directly (`engine="lsp"`).

## How to use it

Just ask Claude. Some examples of what happens behind the scenes:

| You say | Claude uses | Instead of |
|---|---|---|
| "How is this project organised?" | `repo_map`: the most connected files and their functions, in about 1,500 tokens | opening file after file |
| "Fix the bug in `checkout`" | `find_symbol checkout`: just that function | reading the whole file |
| "Where do we send the reminder email?" | `search_code`: plain-English search over whole functions | Grep, then reading every hit |
| "What breaks if I change `apply_discount`?" | `find_references`: every real use, through imports and aliases | a text search full of false hits |
| "Walk me through what happens on checkout" | `call_graph checkout`: what it calls and who calls it, with `file:line` | opening each file in the chain |
| "Rename `format` to `formatValue` everywhere" | `rename_symbol`: preview, then apply | editing file by file |
| "Rewrite `send_reminder` to retry 3 times" | `replace_symbol`: the new function only, syntax-checked | Read + Edit of the file |
| Running a long build or test | the trimmer keeps the start, the end and every error line | thousands of lines of log |
| Coming back the next day | the handoff: requests, tasks, files, commits | explaining everything again |

Also available: `/bluxury-context:handoff` writes a hand-written `HANDOFF.md` with decisions and gotchas, for when
you want more than the automatic one.

Tips:
- Start a **new chat for each new task**. The handoff carries the important facts over, and a short chat costs
  much less per message than a long one.
- Add `# full` at the end of a command when you really need its complete output.
- Add a `.bluxuryignore` file (one pattern per line, like `.gitignore`) to skip generated folders.

## The tools

| Tool | What it does |
|---|---|
| `repo_map` | Ranked map of the project (most-used code first) within a token budget; `focus` ranks around a topic |
| `outline` | Every class, function, method and top-level constant of a file with line ranges and signatures, no bodies. `names_only=true` for the smallest version; a folder gives one line per file |
| `find_symbol` | The exact code of a function, class, method or constant by name (`Class.method` works; several names in one call, comma-separated) |
| `find_references` | Every **real** use of one definition: follows imports, aliases, re-exports, namespace imports, `self`/`this` and simple types. Skips comments, strings, object keys and unrelated things that share the name |
| `call_graph` | What a function calls (each resolved to `file:line`) and who calls it, up to 3 levels deep |
| `rename_symbol` | Rename a definition and its real uses across files. Preview first; `apply=true` writes |
| `replace_symbol` | Rewrite a whole function/class by name. Refuses a change that would break the file's syntax |
| `insert_code` | Add code right before or after a function/class |
| `search_code` | Plain-English search: keywords (BM25) plus local meaning search (Ollama) |
| `index_status` | What is indexed, which languages and parsers |

The index updates itself when files change, and only changed files are parsed again. It is stored in
`~/.bluxury-context` (or `$BLUXURY_CONTEXT_HOME`), never inside your project.

## Benchmarks

Measured on 30 Nov 2026 (Windows 11) on two real projects: a Python + React app (1,174 files, 116 of them code)
and a JavaScript Cloudflare Worker (78 files). Tokens = characters / 4. Every benchmark is in this repo and can be
re-run on your own code: `bench.py`, `bench_vs.py`, `bench_refs.py`.

### 1. Tokens per code question (`bench.py`)

The answer sits in a known function; "found" means the returned code contains it. Baseline: Claude reading the
whole file that holds it.

| Test | Reading the file | **BLuxury Context** |
|---|---|---|
| 60 automatic questions (from the code's own comments, name removed): found | — | **100%** |
| tokens per question | 7,695 | **1,656 (78% fewer)** |
| 12 hand-written plain-English questions: found | — | **67%** (keywords only: 50%) |
| tokens per question | 6,277 | **1,508 (76% fewer)** |
| `find_symbol` by exact name: found | — | **98%** |

Version history of the same test: automatic questions found 83% (v1) → 90% (v2) → 100% (v3+); hand-written
58% → 58% → 67%.

### 2. "Who uses this function?" vs Serena (`bench_refs.py`)

The answer key comes from **real language servers** (pyright for Python, typescript-language-server for
JavaScript/TypeScript), with every file that mentions the name opened. 80 functions and methods, 292 real uses.
"Perfect" means exactly the key: nothing missing, nothing extra.

| | Correct places | Places found | **Perfect answers** | Time per call |
|---|---|---|---|---|
| Plain text search (BLuxury Context v3) | 15–79% | 99–100% | 52/80 | 3–10 ms |
| **BLuxury Context v4** | **99–100%** | **94–100%** | **76/80** | 49–170 ms |
| Serena 2.1.0 (language servers) | 100% | 20–88% | 51/80 | 225–354 ms |

By project: JavaScript Worker, BLuxury Context 40/40 perfect and Serena 14/40; Python app, BLuxury Context 36/40
and Serena 37/40.

### 3. Everyday lookups vs Serena (`bench_vs.py`)

Both called over MCP the way Claude Code calls them, default settings, the same 80 functions.

| | **BLuxury Context** | Serena 2.1.0 |
|---|---|---|
| Find a function by name: found | **80/80** | **80/80** |
| tokens per answer (Worker / app) | **109 / 377** | 154 / 440 |
| time per call (Worker / app) | **28 / 127 ms** | 135 / 242 ms |
| File overview: function listed | **79/80** | 74/80 |
| names-only overview, tokens (Worker / app) | 304 / **93** | **250 / 92** |
| "Who uses it", time per call (Worker / app) | **74 / 190 ms** | 481 / 771 ms |
| Start-up (Worker / app) | **0.3 / 0.9 s** | 2.9 / 5.1 s |
| Call graph | ✅ | ❌ |
| Rename / replace / insert by name | ✅ | ✅ |
| Plain-English search | ✅ | ❌ (regex only) |
| Project map | ✅ | ❌ |
| Automatic handoff, output trimming | ✅ | ❌ |
| Setup | one install, no language servers | a language server per language |

### 4. Command output (`trim_hook.py`, real commands)

| Command | Result |
|---|---|
| repetitive log, 700 lines | 21,026 → 3,546 characters (**83% fewer**), all 8 error lines kept |
| `pytest -q` with failures | 6,545 → 5,316 characters (19% fewer), all 22 error lines kept |
| `pytest -v`, `npm run build` | 11–17% fewer |
| short output (under 6,000 characters) | unchanged |

### 5. Replay of real chats, 4.3 vs 4.4

Two days of real coding chats (541 shell commands, 623,218 tokens of output) put through both versions' hooks:

| | 4.3 | **4.4** |
|---|---|---|
| shell output removed before Claude reads it | under 0.1% | **13.6%** |
| same, all 3,727 commands of older chats too | 0.1% | **8.1%** |
| time the hook adds per command | 0.36 s | **0.13 s** |

This is an upper bound for those chats: Claude then looks at some of those lines again with `find_symbol` or a
ranged Read, and that costs something. It is a replay, not a live A/B test. Use `savings_report.py` for your own
numbers. In those same two days, before 4.4, Claude called the code tools only twice against about 325 plain
lookups; that is what 4.4 sets out to change.

### 6. Browser (4.5), replay of all real browser use

Every browser call in about three weeks of real chats (2,340 screenshots), put through `browser_hook.py`:

| | before | **4.5** |
|---|---|---|
| screenshots | 1,241,000 tokens | **858,000 (31% less)** |
| page text, trees, logs | 1,228,000 tokens | 1,204,000 (2% less) |
| all browser output | 2,469,000 tokens | **2,062,000 (16% less)** |

Each screenshot also stays in the chat for every later message, so the effect on usage is larger than one count.
Live test: a long encyclopedia page went from 24,486 to 6,260 characters, and 0.6-scale screenshots stayed readable.

### 7. Automatic handoff

Tested in real Claude Code sessions: a manual `/compact` ran the PreCompact and PostCompact hooks successfully,
a closed chat saved its handoff, and a brand-new chat in the same folder received it at start-up. The full compact
cycle is also covered by the automated tests. Saving costs no tokens (it reads the chat record, no AI involved).
A new chat receives up to about 1,100 tokens of handoff instead of you re-explaining the task; after a compact, up to
about 500.

### What the numbers don't show (honest limits)

- **Python with complex types:** Serena has a full type checker and is slightly more exact there (37 vs 36 of 40).
  BLuxury Context works out simple types (`x = Foo()`, `-> Foo`, `self.x = Foo()`) but not values returned through
  libraries, and it deliberately doesn't guess very common method names (`.wait()`, `.start()`) on objects of
  unknown type. Use `engine="lsp"` when you need the type checker's answer.
- **Why Serena scored low on the Worker:** that project has no `jsconfig.json`, so Serena's TypeScript server only
  searched the open file. BLuxury Context reads the imports itself and doesn't need one.
- **Vague plain-English questions** still miss about 1 in 3; Claude then falls back to its normal search. Exact
  names (`find_symbol`, `outline`) are always exact.
- **Always-loaded tools cost about 800 tokens per chat** (their descriptions). Very short chats don't earn that back.
- **Framework wiring** (which URL calls which view, dependency injection) isn't understood.
- **A whole real chat, before vs after:** one long real coding chat (a WhatsApp business app feature, made before
  BLuxury Context was installed) produced about 218,000 tokens of tool output. Of that, 25,458 tokens were 9
  whole-file reads (about 20,000 fewer with `outline`/`find_symbol` at the measured rate) and 54,895 tokens were
  25 long command outputs (the trimmer cuts 19–83% of such output). That's roughly **15–25% less tool output** for
  that chat. Talking, planning and short commands aren't reduced at all, so mostly-conversation chats save little.

### Measure your own savings

BLuxury Context counts what it saves while you use it (sizes only, no code), in `~/.bluxury-context/stats.jsonl`:
```
python savings_report.py --days 7
```
It shows calls per tool, tokens used, what reading the whole file or printing the whole output would have cost,
and the total saved. Only clear cases are counted (`find_symbol`, `outline`, `search_code`, trimmed output), so the
total is a floor. `usage_report.py "<session .jsonl>"` shows where one chat's usage went.

## How it works

**Understanding code.** Every file is parsed with [tree-sitter](https://tree-sitter.github.io/) (300+ languages).
Each name in the code gets a role (definition, import, call, type, use, object key); comments and strings never
count. Imports are read per language (Python, JavaScript/TypeScript, Go, Java/Kotlin/Scala, Rust) and linked to
your project's files, so each use points to the definition it really means. Every reference is marked **exact**
(proved through definitions and imports), **likely** (only one definition fits) or **possible** (hidden unless
asked for). Search ranks whole functions with keyword scoring (BM25) plus local meaning search, and the project map
ranks files by how much the rest of the code uses them (PageRank).

**The handoff:**
```
long chat ──► context 80% full ──► PreCompact: facts saved from the chat record (no AI, no tokens)
                                    │
                                    ▼
                              Claude Code compacts ──► PostCompact: Claude's summary saved next to the facts
                                    │
                                    ▼
                              SessionStart: Claude gets the facts back
                                    (exact files, commits, task list: what summaries blur)

chat closed ──► SessionEnd: handoff saved
new chat ──► SessionStart: the newest handoff in full, plus a list of the other recent chats in that folder
```
Handoffs are kept per project (the folder the chat was started in, wherever its shell moves later) in
`~/.bluxury-context/handoffs/`. Work done on another project from this folder is
saved under that project too. Claude Code can't open a new chat window by itself, so after a compact the chat
simply continues in the same window.

### Languages

- **Found by name, tested:** Python, JavaScript, TypeScript, React JSX/TSX, Next.js, Angular, Vue and Svelte
  (the `<script>` part), Go, Rust, Java, Kotlin, C#, C++, PHP, Ruby, Swift, Scala, Lua, Elixir, Dart.
- **Imports followed** (exact references, call graph, rename): Python, JavaScript/TypeScript, Go,
  Java/Kotlin/Scala, Rust. Other languages fall back to "likely" matches.
- **Top-level constants:** JS/TS, Python, Go, Rust, Ruby, PHP, C/C++ `#define`, Swift, Kotlin, Scala, Dart.
- **Searched as text:** SQL, HTML, CSS, JSON, YAML, Markdown and anything without a grammar.

## Settings

| Setting | Effect |
|---|---|
| `BLUXURY_CONTEXT_HANDOFF=0` | handoff off |
| `BLUXURY_CONTEXT_HANDOFF_DAYS` | how old a handoff may be and still be offered to a new chat (default 3) |
| `BLUXURY_CONTEXT_TRIM=0` | output trimmer off |
| `BLUXURY_CONTEXT_GUIDE=0` | no outline-first reads and no reminders |
| `BLUXURY_CONTEXT_BROWSER=0` | browser output left as it is |
| `BLUXURY_CONTEXT_SHOT_SCALE` | screenshot scale when Claude asks for none (default 0.6; 1 = full size) |
| `BLUXURY_CONTEXT_GUIDE_CHARS` | how big a code read must be to come back as an outline (default 12000 characters) |
| `BLUXURY_CONTEXT_STATS=0` | stop recording savings |
| `BLUXURY_CONTEXT_RULES=0` | no tool note at chat start (plugin) |
| `# full` at the end of a command | that command's output untrimmed |
| `BLUXURY_CONTEXT_HOME` | where indexes and handoffs are stored (default `~/.bluxury-context`) |
| `BLUXURY_CONTEXT_OLLAMA`, `BLUXURY_CONTEXT_EMBED_MODEL` | Ollama address and embedding model |
| `BLUXURY_CONTEXT_LSP_PYTHON`, `BLUXURY_CONTEXT_LSP_TS`, … | language server command for `engine="lsp"` |

## Privacy

Everything runs locally. Your code, indexes and handoffs stay in `~/.bluxury-context` on your machine. The only
network use is installing the Python packages (PyPI), downloading language grammars on first use (GitHub), and,
if you use it, your own local Ollama.

## Development

```
python -m unittest discover -s tests -v
```
51 tests: every tool over real MCP, references through imports, aliases and re-exports, rename, call graph, the
handoff cycle, the outline-first reads, the reminder, the browser saver and the trimmer. They run on GitHub for Windows, macOS and Linux on every push.

## Changes

**4.5.0**
- Browser saver for Claude in Chrome and the desktop app's built-in browser: screenshots at 0.6 scale unless Claude
  asks for a size (zoom and screenshots saved for you are never changed), long page text, element trees and logs
  shortened with the full text saved, exact repeats replaced by a note. It never approves anything on your behalf:
  it only changes the size of the screenshot asked for.

**4.4.0**
- Outline first for whole-file reads and wide code listings; the same request again gives the full text, and after
  three such repeats guidance stops for that chat.
- `outline`, `find_symbol`, `find_references` and `search_code` load without a tool-search step; several names or
  files in one call; absolute paths, other projects and paths relative to a sub-folder work.
- Handoff saved under the project instead of wherever the shell was (a new chat could miss it); older ones saved
  under sub-folders are found. Claude's thinking no longer crowds out the summary, files changed by scripts are
  listed, a chat that only said "hi" no longer hides real work, and the note after a compact is much shorter.
- Trimmer: `| tail` and `| head` no longer switch it off, search hits are shortened instead of cut away, nothing is
  trimmed for under 10% gain. Project map: code before tests and scripts. Hooks run about 2.7 times faster.

## License

[MIT](LICENSE) © 2026 hasyaramprakash7. Free to use, change and share, including commercially; keep the copyright
notice.
