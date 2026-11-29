import json, sys, collections
p = sys.argv[1]
rows = [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]
def group(name):
    if name.startswith("mcp__claude-in-chrome__"): return "Claude in Chrome"
    if name.startswith("mcp__Claude_Browser__"): return "Built-in browser (screenshots, pages)"
    if name.startswith("mcp__visualize__"): return "Charts / diagrams"
    if name.startswith("mcp__ccd_"): return "App bookkeeping (task list, wrap-up)"
    if name.startswith("mcp__"): return "Other connectors"
    if name in ("WebSearch", "WebFetch"): return "Web research"
    if name in ("Read", "Write", "Edit", "Glob", "Grep", "NotebookEdit"): return "File operations"
    if name in ("Bash", "PowerShell", "TaskStop", "Monitor"): return "Running commands"
    return "Everything else"
# map tool_use id -> group
tid_group = {}
for r in rows:
    m = r.get("message") or {}
    if r.get("type") == "assistant" and isinstance(m.get("content"), list):
        for b in m["content"]:
            if b.get("type") == "tool_use": tid_group[b["id"]] = group(b["name"])
def size(c):
    if isinstance(c, str): return len(c) / 4
    if isinstance(c, list):
        t = 0
        for b in c:
            if b.get("type") == "text": t += len(b.get("text", "")) / 4
            elif b.get("type") == "image": t += 1500
        return t
    return 0
cost = collections.Counter()
live = collections.Counter()   # tokens sitting in context by group
seen_msg = set()
first_base = None
turns = 0
for r in rows:
    m = r.get("message") or {}
    if r.get("type") == "user" and isinstance(m.get("content"), list):
        for b in m["content"]:
            if b.get("type") == "tool_result":
                live[tid_group.get(b.get("tool_use_id"), "Everything else")] += size(b.get("content"))
    if r.get("type") == "user" and r.get("isCompactSummary"):
        live.clear()
    if r.get("type") != "assistant": continue
    u = m.get("usage")
    mid = m.get("id")
    if not u or mid in seen_msg: continue
    seen_msg.add(mid); turns += 1
    inp, cw, cr, out = u.get("input_tokens",0), u.get("cache_creation_input_tokens",0), u.get("cache_read_input_tokens",0), u.get("output_tokens",0)
    total_in = inp + cw + cr
    if first_base is None: first_base = total_in
    eff_in = inp + 2*cw + 0.1*cr
    base = min(first_base, total_in)
    shares = dict(live); used = sum(shares.values())
    instr = base
    rest = max(total_in - base - used, 0)
    parts = {"Claude's instructions (re-read each turn)": instr, "Conversation (your messages + my replies)": rest}
    for g, v in shares.items(): parts[g] = parts.get(g, 0) + v
    tot = sum(parts.values()) or 1
    for g, v in parts.items(): cost[g] += eff_in * v / tot
    # output: attribute to tools called in this message, else conversation
    gs = [group(b["name"]) for b in m.get("content", []) if isinstance(b, dict) and b.get("type") == "tool_use"]
    g = gs[0] if gs else "Conversation (your messages + my replies)"
    cost[g] += 5 * out
T = sum(cost.values())
print("turns", turns, "effective_total", int(T))
for g, v in cost.most_common(): print(f"{g}\t{v/T*100:.1f}")
