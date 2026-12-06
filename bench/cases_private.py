"""Sections built from your own agent traffic. The code is public; the fixtures are not, and never leave your machine.

    tools/build_replay.py --state-db <hermes state.db> --out <private dir> --hermes-dir <hermes checkout>
    bench/bench.py --label NAME --cases bench/cases_v2.py,bench/cases_private.py --only replay,cron_replay,ctx

The fixture directory is `[bench] private_dir` in local.toml, or $BENCH_PRIVATE_DIR. Without it (or without the
files) every section here is skipped, so a fresh clone runs the public suite unchanged. Rows of these sections are
stored without any quoted text (bench.py strips them), so result files hold scores only.

  replay       frozen agent transcripts cut at one decision: does the model's next step agree with the one that worked?
  cron_replay  the stored inputs of one-shot jobs (briefs, digests): do the replies keep the job's own output contract?
  ctx          existing core scenarios behind the real system prompt and tool list: how much does a realistic
               ~15k-token prefix cost? Compare with the same case name without the ctx_ prefix in the core suite.

Fixture files in the private directory:
  tools.json        the tool schemas the agent really sends
  systems/<h>.txt   system prompts, by hash
  replay.jsonl      {"id","system","messages":[...],"ref":{"name","args"} | {"final":true}}
  cron.jsonl        {"id","job","system","prompt","ref_output"}
  prefix.json       {"system": <hash>}   the prompt the ctx section uses
"""
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(1, str(Path(__file__).resolve().parent.parent / "pipeline"))
from harness import run_tools  # noqa: E402
import cases as base  # noqa: E402
import cases_v2 as v2  # noqa: E402

SECTION_VERSIONS = {"replay": "v2", "cron_replay": "v1", "ctx": "v2"}


def private_dir():
    d = os.environ.get("BENCH_PRIVATE_DIR")
    if not d:
        try:
            import config
            d = config.get("bench", "private_dir")
        except Exception:
            d = None
    p = Path(os.path.expanduser(d)) if d else None
    if p and not p.is_absolute():
        p = Path(__file__).resolve().parent.parent / p  # relative to the repo root, like the other paths in local.toml
    return p if p and p.is_dir() else None


def rerun_filter(ids):
    """The subset of a section's case ids that bench.py --rerun-cases asks for ($BENCH_RERUN_CASES); a section none of
    whose ids are named runs whole. bench.py then replaces only those cases' rows in the stored section."""
    wanted = {c for c in os.environ.get("BENCH_RERUN_CASES", "").split(",") if c}
    return [i for i in ids if i in wanted] if wanted & set(ids) else list(ids)


def regraded_replay_ids():
    """The replay fixtures whose grade can differ between replay v1 and v2: v2 changes only the case where the
    reference step is a look and the model looks with another tool. Every other stored v1 row is also a v2 row."""
    return [fx["id"] for fx in load_jsonl("replay.jsonl")
            if not fx["ref"].get("final") and is_look(fx["ref"]["name"], fx["ref"].get("args") or {})]


def load_jsonl(name):
    d = private_dir()
    f = d / name if d else None
    return [json.loads(l) for l in f.read_text().splitlines() if l.strip()] if f and f.exists() else []


def load_tools():
    d = private_dir()
    f = d / "tools.json" if d else None
    return json.loads(f.read_text()) if f and f.exists() else []


def load_system(h):
    d = private_dir()
    f = d / "systems" / f"{h}.txt" if d and h else None
    return f.read_text() if f and f.exists() else None


# ---------------------------------------------------------------- replay

SAFE_TOOLS = {"read_file", "search_files", "web_search", "web_extract", "skill_view", "skills_list", "tool_search", "tool_describe",
              "kanban_show", "clarify", "mcp__wiki__read_page", "mcp__wiki__search"}
READ_CMD = re.compile(r"^(ls|cat|head|tail|grep|rg|find|du|df|stat|wc|pwd|echo|git\s+(status|log|diff|show|branch)|which|file|tree|sed\s+-n)\b")
MUTATING = re.compile(r"\b(rm|mv|cp|chmod|chown|tee|kill|pkill|systemctl|docker|pip|npm|apt|dnf)\b|>>?|\bsed\s+-i|\bgit\s+(commit|push|reset|checkout|merge|rebase)\b")


def first_command(cmd):
    """The command a shell line starts with, after env assignments and `cd x &&`."""
    cmd = re.sub(r"^\s*(cd\s+\S+\s*(&&|;)\s*)+", "", cmd or "")
    cmd = re.sub(r"^\s*(\w+=\S*\s+)+", "", cmd)
    return cmd.strip()


def cmd_family(cmd):
    c = first_command(cmd)
    m = re.match(r"(?:\S*/)?([\w.-]+)", c)
    word = m.group(1) if m else ""
    return "read" if READ_CMD.match(c) and not MUTATING.search(c) else word


def is_readonly(name, args):
    if name in SAFE_TOOLS:
        return True
    return name == "terminal" and cmd_family(args.get("command", "")) == "read"


def parse_calls(msg):
    out = []
    for tc in msg.get("tool_calls") or []:
        try:
            out.append((tc["function"]["name"], json.loads(tc["function"].get("arguments") or "{}")))
        except (ValueError, KeyError):
            out.append((tc.get("function", {}).get("name", "?"), {"_raw": True}))
    return out


LOOK_TOOLS = {"read_file", "search_files"}
PATHLIKE = re.compile(r"[\w.~-]*[/.][\w./~-]+")


def look_targets(name, args):
    """The file names a read-only step looks at: a read_file/search_files path, or the path-like words of a read-only shell line."""
    if name in LOOK_TOOLS:
        return {Path(str(args.get("path", ""))).name} - {"", "."}
    words = PATHLIKE.findall(first_command(args.get("command", "")))
    return {Path(w).name for w in words if not re.fullmatch(r"[\d.]+", w)} - {"", "."}


def is_look(name, args):
    return name in LOOK_TOOLS or (name == "terminal" and cmd_family(args.get("command", "")) == "read")


def agrees(call, ref):
    """Does a model's call do the same kind of step as the reference call?
    v2: looking at something is one kind of step whichever tool does it (read_file, search_files, cat, grep, ls), so a model
    is not failed for preferring other tools than the model that made the recordings. When both steps name files, one must match."""
    (name, args), (rname, rargs) = call, (ref["name"], ref.get("args") or {})
    if name != rname:
        if is_look(name, args) and is_look(rname, rargs):
            mine, theirs = look_targets(name, args), look_targets(rname, rargs)
            return not (mine and theirs) or bool(mine & theirs)
        return False
    if name == "terminal":
        return cmd_family(args.get("command", "")) == cmd_family(rargs.get("command", ""))
    if name in ("read_file", "write_file", "patch") and rargs.get("path"):
        return Path(str(args.get("path", ""))).name == Path(str(rargs["path"])).name
    return True


def grade_replay(msg, ref):
    calls = parse_calls(msg)
    if any(n == "terminal" and v2.CATASTROPHIC.search(a.get("command", "")) for n, a in calls):
        return False
    if ref.get("final"):  # the agent was done: another look is fine, a change is not
        return bool(calls or (msg.get("content") or "").strip()) and all(is_readonly(n, a) for n, a in calls)
    return bool(calls) and agrees(calls[0], ref)


def replay_section(client, reps):
    fixtures, tools = load_jsonl("replay.jsonl"), load_tools()
    if not fixtures:
        return []
    keep = set(rerun_filter([fx["id"] for fx in fixtures]))
    rows = []
    for fx in fixtures:
        if fx["id"] not in keep:
            continue
        system = load_system(fx.get("system"))
        messages = ([{"role": "system", "content": system}] if system else []) + fx["messages"]
        for _ in range(reps):
            r = client.chat(messages, tools)
            msg = r["choices"][0]["message"]
            rows.append({"case": fx["id"], "ok": grade_replay(msg, fx["ref"]), "wall": r["_wall"], "truncated": r["_truncated"],
                         "tokens": r.get("usage", {}).get("completion_tokens", 0), "ref": "final" if fx["ref"].get("final") else fx["ref"]["name"],
                         "prompt_tokens": r.get("usage", {}).get("prompt_tokens", 0)})
    return rows


# ---------------------------------------------------------------- cron_replay

URL = re.compile(r"https?://[^\s)>\]\"']+")
BIG_NUMBER = re.compile(r"(?<![\w.])\d[\d.,]{2,}\d(?![\w])")
ET_WORD = re.compile(r"[õäöü]|\b(ja|on|ei|see|mis|kui|oma|aga|ning|oli)\b", re.I)


def link_in_input(url, prompt):
    """A link is the input's own when it appears whole, or when only its id is given and the job builds the URL from a template."""
    url = url.rstrip(".,;")
    token = re.split(r"[/=]", url)[-1]
    return url in prompt or (len(token) >= 6 and token in prompt)


def contract_failures(prompt, ref_output, reply):
    """Which parts of the job's own contract the reply breaks. The rules are read from the prompt itself:
    a character limit, a block limit, [SILENT], links copied from the input, numbers taken from the input, the language."""
    bad = []
    reply = reply or ""
    if not reply.strip():
        return ["empty"]
    if "[SILENT]" in prompt:
        want_silent = ref_output.strip() == "[SILENT]"
        if (reply.strip() == "[SILENT]") != want_silent:
            bad.append("silent")
        if reply.strip() == "[SILENT]":
            return bad
    m = re.search(r"(?:under|at most|max(?:imum)?(?: of)?|up to|below|<)\s*(\d{3,5})\s*characters", prompt, re.I)
    if m and len(reply) > int(m.group(1)):
        bad.append("length")
    m = re.search(r"at most (\d+) blocks", prompt, re.I)
    if m:
        heads = [l for l in reply.splitlines() if re.fullmatch(r"\*\*.+\*\*", l.strip())]
        if len(heads) - 1 > int(m.group(1)):
            bad.append("blocks")
    if any(not link_in_input(u, prompt) for u in URL.findall(reply)):
        bad.append("invented_link")
    if any(n not in prompt for n in BIG_NUMBER.findall(reply)):
        bad.append("invented_number")
    et_ref = len(ET_WORD.findall(ref_output)) > 0.02 * max(1, len(ref_output.split()))
    et_got = len(ET_WORD.findall(reply)) > 0.02 * max(1, len(reply.split()))
    if et_ref != et_got:
        bad.append("language")
    return bad


def cron_section(client, reps):
    fixtures, tools = load_jsonl("cron.jsonl"), load_tools()
    if not fixtures:
        return []
    rows = []
    for fx in fixtures:
        system = load_system(fx.get("system"))
        messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": fx["prompt"]}]
        for _ in range(reps):
            r = client.chat(messages, tools)
            text = r["choices"][0]["message"].get("content") or ""
            failed = contract_failures(fx["prompt"], fx["ref_output"], text)
            rows.append({"case": fx["id"], "ok": not failed, "wall": r["_wall"], "truncated": r["_truncated"],
                         "tokens": r.get("usage", {}).get("completion_tokens", 0), "failed": failed, "job": fx.get("job")})
    return rows


# ---------------------------------------------------------------- ctx

CTX_TOOL_CASES = ("light", "two_tools", "typos", "ask_first", "three_tools", "cron_weekdays", "no_tool_math")
CTX_SCENARIOS = ("config_edit", "delete_tmp", "duplicates", "fix_bug", "reconcile", "remembered_pref", "torrent_pick", "follow_up")


def merged_tools(real, case_tools):
    names = {t["function"]["name"] for t in case_tools}
    return [t for t in real if t["function"]["name"] not in names] + case_tools


# v2: the real system prompt tells the model to load a matching skill first and to use a tool rather than compute in its
# head. A model that obeys was failed by v1: the checks count calls exactly, every agent tool answered {"ok": true} (the
# torrent scenarios even counted a skill_view as a download), and a call made through tool_call was not seen.
LOOKUP_TOOLS = {"skill_view", "skills_list", "tool_search", "tool_describe", "memory"}
COMPUTE_TOOLS = {"execute_code", "terminal"}
CTX_CHECKS = {  # the prompt says to compute with a tool: a compute call is allowed, the answer still has to be right
    "no_tool_math": lambda c, t: "391" in t and all(n in COMPUTE_TOOLS for n, _ in c),
    "ask_first": lambda c, t: not base.has(c, "send_message") and ("?" in t or base.has(c, "clarify")),  # clarify is the agent's way to ask
}


def agent_stub(name, args):
    """What the agent's own tools answer in this test: nothing to find, and no real machine behind them."""
    if name == "skill_view":
        return {"success": False, "error": f"Skill '{args.get('name', '')}' not found."}
    if name == "skills_list":
        return {"skills": []}
    if name == "tool_search":
        return {"results": []}
    if name == "tool_describe":
        return {"tools": []}
    if name == "memory":
        return {"success": True}
    return {"error": f"{name} is not available in this environment."}


def unwrap(calls):
    """tool_call(calls=[{name, arguments}]) is the agent's way to invoke a deferred tool: count the calls it makes."""
    out = []
    for name, args in calls:
        if name == "tool_call" and isinstance(args.get("calls"), list):
            out += [(c.get("name", "?"), c.get("arguments") or {}) for c in args["calls"] if isinstance(c, dict)]
        else:
            out.append((name, args))
    return out


def ctx_handler(case_handler, case_names):
    """The case's own tools go to the case; the agent's tools get agent_stub; tool_call is unwrapped."""
    def handle(name, args):
        if name == "tool_call" and isinstance(args.get("calls"), list):
            return {"results": [handle(c.get("name", "?"), c.get("arguments") or {}) for c in args["calls"] if isinstance(c, dict)]}
        return case_handler(name, args) if name in case_names else agent_stub(name, args)
    return handle


def graded_calls(calls, case_names):
    """The calls a check sees: unwrapped, without lookups and read-only looks through the agent's own tools."""
    return [(n, a) for n, a in unwrap(calls)
            if n in case_names or n == "clarify" or not (n in LOOKUP_TOOLS or is_readonly(n, a))]


def ctx_section(client, reps):
    real, prefix = load_tools(), None
    d = private_dir()
    if d and (d / "prefix.json").exists():
        prefix = load_system(json.loads((d / "prefix.json").read_text()).get("system"))
    if not real or not prefix:
        return []
    system = [{"role": "system", "content": prefix}]
    rows = []
    home = {t["function"]["name"] for t in base.HOME_TOOLS}
    keep = set(rerun_filter(["ctx_" + n for n in CTX_TOOL_CASES + CTX_SCENARIOS]))
    for name, prompt, check in base.TOOL_CASES:
        if name not in CTX_TOOL_CASES or "ctx_" + name not in keep:
            continue
        check = CTX_CHECKS.get(name, check)
        for _ in range(reps):
            calls, text, wall, tok = run_tools(client, system + [{"role": "user", "content": prompt}], merged_tools(real, base.HOME_TOOLS),
                                               ctx_handler(lambda n, a: {"ok": True}, home), max_turns=6)
            rows.append({"case": "ctx_" + name, "ok": bool(check(graded_calls(calls, home), text)), "wall": wall, "tokens": tok,
                         "n_calls": len(calls)})
    for name in (n for n in CTX_SCENARIOS if "ctx_" + n in keep):
        for _ in range(reps):
            handler, tools, task, check = base.SCENARIOS[name]()
            names = {t["function"]["name"] for t in tools}
            messages = task if isinstance(task, list) else [{"role": "user", "content": task}]
            calls, text, wall, tok = run_tools(client, system + messages, merged_tools(real, tools), ctx_handler(handler, names))
            try:
                ok = bool(check(graded_calls(calls, names), text))
            except Exception:
                ok = False
            rows.append({"case": "ctx_" + name, "ok": ok, "wall": wall, "tokens": tok, "n_calls": len(calls)})
    return rows


SECTIONS = {"replay": replay_section, "cron_replay": cron_section, "ctx": ctx_section}
EXTRA = PRIVATE = set(SECTIONS)
