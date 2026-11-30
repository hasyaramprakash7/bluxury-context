<!-- bluxury-context:start -->
## Saving tokens (bluxury-context)
- Before reading a big file, use the bluxury-context tools: `outline` (a file's functions with line numbers),
  `find_symbol` (one function/class by name), `repo_map` (project overview), `search_code` (plain-English search).
  Then Read only the lines you need. Always Read the exact lines before editing them.
- To understand or change code across files: `find_references` (real uses of one definition, through imports),
  `call_graph` (what a function calls / who calls it), `rename_symbol` (preview, then apply=true),
  `replace_symbol` / `insert_code` (rewrite or add a whole function without reading the file first).
- Long command output is trimmed automatically; the trimmed note gives the path of the full log if you need it.
  Add `# full` to a command only when the complete output is really needed.
- In the browser, read page text (get_page_text / read_page / javascript) first; take a screenshot only to judge
  how something looks, and prefer a scaled-down screenshot.
- Don't re-read files you just wrote or edited.
- A handoff is saved automatically before every compact and when a chat ends; a new chat in the same folder gets it.
  If the project folder has `HANDOFF.md` (written by `/handoff`), read it at the start of the session.
- When the user switches to an unrelated task, suggest a fresh session.
<!-- bluxury-context:end -->
