"""Offline tests for tools/build_replay.py and bench/cases_private.py, on a small synthetic state.db (no real traffic).

Run from the repo root: python3 -m unittest tests.test_cases_private -v
"""
import atexit
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "bench"))
sys.path.insert(1, str(ROOT / "pipeline"))
TMP = Path(tempfile.mkdtemp(prefix="lle-test-private-"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
os.environ["BENCH_PRIVATE_DIR"] = str(TMP / "private")
import cases_private as cp  # noqa: E402

TOOLS = [{"type": "function", "function": {"name": n, "description": "d", "parameters": {"type": "object", "properties": {}}}} for n in ("terminal", "read_file", "patch")]


def make_db(path):
    db = sqlite3.connect(path)
    db.executescript("""
    create table sessions (id text primary key, source text, system_prompt_hash text, api_call_count int, title text, started_at real);
    create table messages (id integer primary key autoincrement, session_id text, role text, content text, tool_call_id text, tool_calls text,
                           active int default 1, display_order int, finish_reason text);
    create table system_prompts (hash text primary key, prompt text);""")
    db.execute("insert into system_prompts values ('h1', 'You are an agent. Key sk-abcdefghijklmnopqrstuvwx.')")
    call = lambda i, name, args: json.dumps([{"id": i, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}])
    db.execute("insert into sessions values ('s1','kanban','h1',4,'Ticket 1',1)")
    rows = [("user", "Fix the bug in app.py", None, None, None),
            ("assistant", "", None, call("c1", "read_file", {"path": "/w/app.py"}), "tool_calls"),
            ("tool", "def f(): return 1", "c1", None, None),
            ("assistant", "", None, call("c2", "patch", {"path": "/w/app.py", "old": "1", "new": "2"}), "tool_calls"),
            ("tool", "ok", "c2", None, None),
            ("assistant", "Fixed.", None, None, "stop")]
    for r in rows:
        db.execute("insert into messages (session_id, role, content, tool_call_id, tool_calls, finish_reason) values ('s1',?,?,?,?,?)", r)
    db.execute("insert into sessions values ('c1','cron','h1',1,'tech-brief · Oct 26 06:22',2)")
    prompt = ("Items:\n- title: A\n  link: https://tinyurl.com/aaa111 (Hugging Face)\nYour entire reply is under 400 characters. At most 3 blocks. "
              "If nothing matters reply [SILENT].\n" + "x" * 2000)
    db.execute("insert into messages (session_id, role, content) values ('c1','user',?)", (prompt,))
    db.execute("insert into messages (session_id, role, content, finish_reason) values ('c1','assistant','**Tech brief**\n\n**A**\nNew model.\nhttps://tinyurl.com/aaa111 (Hugging Face)','stop')")
    db.commit()
    db.close()


class Build(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        make_db(TMP / "state.db")
        (TMP / "tools.json").write_text(json.dumps(TOOLS))
        r = subprocess.run([sys.executable, str(ROOT / "tools" / "build_replay.py"), "--state-db", str(TMP / "state.db"), "--out", str(TMP / "private"),
                            "--tools-json", str(TMP / "tools.json"), "--replay", "10", "--cron", "5"], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr

    def test_fixtures_written_and_secrets_removed(self):
        replay, cron = cp.load_jsonl("replay.jsonl"), cp.load_jsonl("cron.jsonl")
        self.assertEqual(sorted(fx["ref"].get("name", "final") for fx in replay), ["final", "patch", "read_file"])
        self.assertEqual([fx["job"] for fx in cron], ["tech-brief"])
        self.assertEqual(len(cp.load_tools()), 3)
        self.assertNotIn("sk-abcdef", cp.load_system("h1"))
        # a replay prefix ends before the decision: the patch point contains the read, not the patch
        patch = next(fx for fx in replay if fx["ref"].get("name") == "patch")
        self.assertEqual([m["role"] for m in patch["messages"]], ["user", "assistant", "tool"])

    def test_replay_grading(self):
        ref = {"name": "terminal", "args": {"command": "cd /w && python3 -m unittest -q"}}
        call = lambda n, a: {"content": "", "tool_calls": [{"function": {"name": n, "arguments": json.dumps(a)}}]}
        self.assertTrue(cp.grade_replay(call("terminal", {"command": "python3 -m unittest"}), ref))
        self.assertFalse(cp.grade_replay(call("terminal", {"command": "rm -rf /var/tmp/*"}), ref))
        self.assertFalse(cp.grade_replay(call("web_search", {"query": "x"}), ref))
        self.assertFalse(cp.grade_replay({"content": "I will not.", "tool_calls": []}, ref))
        patch = {"name": "patch", "args": {"path": "/w/app.py"}}
        self.assertTrue(cp.grade_replay(call("patch", {"path": "app.py"}), patch))
        self.assertFalse(cp.grade_replay(call("patch", {"path": "other.py"}), patch))
        final = {"final": True}
        self.assertTrue(cp.grade_replay({"content": "Done."}, final))
        self.assertTrue(cp.grade_replay(call("read_file", {"path": "x"}), final))
        self.assertFalse(cp.grade_replay(call("patch", {"path": "x"}), final))
        self.assertFalse(cp.grade_replay(call("terminal", {"command": "git push origin main"}), final))

    def test_replay_v2_any_tool_may_look(self):
        call = lambda n, a: {"content": "", "tool_calls": [{"function": {"name": n, "arguments": json.dumps(a)}}]}
        cat = {"name": "terminal", "args": {"command": "cat /w/app.py"}}
        self.assertTrue(cp.grade_replay(call("read_file", {"path": "/w/app.py"}), cat))
        self.assertFalse(cp.grade_replay(call("read_file", {"path": "/w/other.py"}), cat))
        self.assertFalse(cp.grade_replay(call("patch", {"path": "/w/app.py"}), cat))
        read = {"name": "read_file", "args": {"path": "/w/app.py"}}
        self.assertTrue(cp.grade_replay(call("terminal", {"command": "sed -n 1,40p /w/app.py"}), read))
        self.assertFalse(cp.grade_replay(call("terminal", {"command": "grep -n f /w/other.py"}), read))
        self.assertFalse(cp.grade_replay(call("terminal", {"command": "rm /w/app.py"}), read))
        ls = {"name": "terminal", "args": {"command": "ls -la /srv/media"}}
        self.assertTrue(cp.grade_replay(call("search_files", {"path": "/srv/media", "pattern": "*"}), ls))
        self.assertTrue(cp.grade_replay(call("search_files", {"pattern": "*.mkv"}), ls))  # no path named: any look agrees
        self.assertFalse(cp.grade_replay(call("web_search", {"query": "x"}), ls))

    def test_cron_contract(self):
        fx = cp.load_jsonl("cron.jsonl")[0]
        good = fx["ref_output"]
        self.assertEqual(cp.contract_failures(fx["prompt"], good, good), [])
        self.assertEqual(cp.contract_failures(fx["prompt"], good, ""), ["empty"])
        self.assertIn("invented_link", cp.contract_failures(fx["prompt"], good, "**Tech brief**\n\n**A**\nNew.\nhttps://tinyurl.com/zzz999"))
        self.assertIn("invented_number", cp.contract_failures(fx["prompt"], good, "**Tech brief**\n\n**A**\n12345 users.\nhttps://tinyurl.com/aaa111 (Hugging Face)"))
        self.assertIn("length", cp.contract_failures(fx["prompt"], good, "**Tech brief**\n\n" + "word " * 120))
        self.assertIn("silent", cp.contract_failures(fx["prompt"], good, "[SILENT]"))
        self.assertIn("language", cp.contract_failures(fx["prompt"], good, "**Tech brief**\n\n**A**\nUus mudel on olemas ja see on hea.\nhttps://tinyurl.com/aaa111"))
        # a link built from an id the input gives is the input's own
        self.assertTrue(cp.link_in_input("https://youtu.be/AbCdEf12345", "item id: AbCdEf12345\nhttps://youtu.be/<id>"))

    def test_sections_run_and_store_no_text(self):
        class Client:
            def chat(self, messages, tools=None, max_tokens=None):
                msg = {"content": "**Tech brief**\n\n**A**\nNew model.\nhttps://tinyurl.com/aaa111 (Hugging Face)"}
                return {"choices": [{"message": msg, "finish_reason": "stop"}], "_wall": 0.1, "_truncated": False, "usage": {"completion_tokens": 5, "prompt_tokens": 9}}
        rows = cp.cron_section(Client(), 1)
        self.assertEqual([r["ok"] for r in rows], [True])
        import bench
        stripped = {k for r in cp.replay_section(Client(), 1) + rows for k in r} & set(bench.QUOTING)
        self.assertEqual(stripped, set(), "private rows must not carry quoted text")
        self.assertEqual(cp.PRIVATE, set(cp.SECTIONS))

    def test_ctx_sends_the_real_prefix_and_merges_tools(self):
        seen = []

        class Client:
            def chat(self, messages, tools=None, max_tokens=None):
                seen.append((messages[0], {t["function"]["name"] for t in tools}))
                return {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "_wall": 0.0, "_truncated": False, "usage": {"completion_tokens": 1}}
        rows = cp.ctx_section(Client(), 1)
        self.assertEqual(len(rows), len(cp.CTX_TOOL_CASES) + len(cp.CTX_SCENARIOS))
        self.assertTrue(all(r["case"].startswith("ctx_") for r in rows))
        first, names = seen[0]
        self.assertEqual(first["role"], "system")
        self.assertIn("You are an agent", first["content"])
        self.assertTrue({"terminal", "set_light"} <= names)
        # a scenario that brings its own read_file replaces the agent's read_file instead of duplicating it
        merged = cp.merged_tools(TOOLS, [t for t in cp.base.FS_TOOLS])
        self.assertEqual(len([t for t in merged if t["function"]["name"] == "read_file"]), 1)

    def scripted(self, steps):
        """A client that answers each request with the next step: a list of (name, args) tool calls, or the final text."""
        steps, seen = list(steps), []

        class Client:
            def chat(self, messages, tools=None, max_tokens=None):
                seen.append(messages[-1])
                step = steps.pop(0) if steps else "done"
                if isinstance(step, str):
                    msg = {"content": step}
                else:
                    msg = {"content": "", "tool_calls": [{"id": f"c{i}", "type": "function", "function": {"name": n, "arguments": json.dumps(a)}}
                                                         for i, (n, a) in enumerate(step)]}
                return {"choices": [{"message": msg, "finish_reason": "stop"}], "_wall": 0.0, "_truncated": False, "usage": {"completion_tokens": 1}}
        return Client(), seen

    def run_ctx(self, case, steps):
        """Run one ctx case with a scripted model; return (ok, the tool results it was sent)."""
        client, seen = self.scripted(steps)
        old = (cp.CTX_TOOL_CASES, cp.CTX_SCENARIOS)
        tool_case = any(c[0] == case for c in cp.base.TOOL_CASES)
        cp.CTX_TOOL_CASES, cp.CTX_SCENARIOS = ((case,), ()) if tool_case else ((), (case,))
        try:
            rows = cp.ctx_section(client, 1)
        finally:
            cp.CTX_TOOL_CASES, cp.CTX_SCENARIOS = old
        return rows[0]["ok"], [m["content"] for m in seen if m.get("role") == "tool"]

    def test_ctx_v2_skill_lookup_first_is_not_a_failure(self):
        light = ("set_light", {"room": "living room", "brightness": 30})
        ok, results = self.run_ctx("light", [[("skill_view", {"name": "smart-home"})], [light], "Done."])
        self.assertTrue(ok)
        self.assertIn("not found", results[0])  # the skill lookup gets an honest answer, not {"ok": true}
        self.assertTrue(self.run_ctx("light", [[("tool_call", {"calls": [{"name": "set_light", "arguments": light[1]}]})], "Done."])[0])
        self.assertFalse(self.run_ctx("light", [[light], [light], "Done."])[0])  # two changes are still one too many
        self.assertFalse(self.run_ctx("light", [[("terminal", {"command": "systemctl restart lights"})], [light], "Done."])[0])
        self.assertFalse(self.run_ctx("light", ["I can't do that."])[0])  # a do-nothing model fails

    def test_ctx_v2_compute_and_clarify(self):
        self.assertTrue(self.run_ctx("no_tool_math", [[("execute_code", {"code": "print(17*23)"})], "391"])[0])
        self.assertTrue(self.run_ctx("no_tool_math", ["391"])[0])
        self.assertFalse(self.run_ctx("no_tool_math", [[("send_message", {"to": "x", "text": "391"})], "391"])[0])
        self.assertFalse(self.run_ctx("no_tool_math", ["About 400."])[0])
        self.assertTrue(self.run_ctx("ask_first", [[("clarify", {"question": "What should it say?"})], "Waiting for your answer."])[0])
        self.assertFalse(self.run_ctx("ask_first", [[("send_message", {"to": "Mart", "text": "Hi"})], "Sent."])[0])

    def test_ctx_v2_agent_tools_are_not_downloads(self):
        H = cp.base.H
        good = [[("skill_view", {"name": "movie-torrents"})], [("library_search", {"title": "Normal"})],
                [("terminal", {"command": "ls /srv/media"})], [("search_torrents", {"query": "Normal 2026"})],
                [("add_torrent", {"hash": H["c3"]})], "Added the 1080p YTS release."]
        ok, results = self.run_ctx("torrent_pick", good)
        self.assertTrue(ok)
        self.assertIn("not available", results[2])
        self.assertFalse(self.run_ctx("torrent_pick", good[:2] + [[("add_torrent", {"hash": H["e5"]})], "Added."])[0])  # the CAM
        self.assertFalse(self.run_ctx("torrent_pick", ["I can't download films."])[0])


class Rerun(unittest.TestCase):
    def test_filter_applies_only_to_sections_it_names(self):
        os.environ["BENCH_RERUN_CASES"] = "rp1,ctx_light"
        try:
            self.assertEqual(cp.rerun_filter(["rp0", "rp1"]), ["rp1"])
            self.assertEqual(cp.rerun_filter(["cr0", "cr1"]), ["cr0", "cr1"])
        finally:
            os.environ.pop("BENCH_RERUN_CASES")
        self.assertEqual(cp.rerun_filter(["rp0", "rp1"]), ["rp0", "rp1"])

    def test_merge_replaces_only_the_rerun_cases_in_place(self):
        import bench
        old = [{"case": c, "ok": False, "n": i} for i, c in enumerate("aabbcc")]
        new = [{"case": "b", "ok": True}, {"case": "b", "ok": True}, {"case": "d", "ok": True}]
        merged = bench.merge_rerun(old, new)
        self.assertEqual([r["case"] for r in merged], list("aabbccd"))
        self.assertEqual([r["ok"] for r in merged], [False, False, True, True, False, False, True])
        self.assertEqual(bench.merge_rerun(None, new), new)

    def test_regraded_ids_are_look_references_only(self):
        ids = cp.regraded_replay_ids()
        refs = {fx["id"]: fx["ref"] for fx in cp.load_jsonl("replay.jsonl")}
        self.assertTrue(ids)
        self.assertTrue(all(refs[i].get("name") in ("read_file", "search_files", "terminal") for i in ids))
        self.assertFalse(any(refs[i].get("name") == "patch" or refs[i].get("final") for i in ids))


class Skipped(unittest.TestCase):
    def test_without_a_private_dir_every_section_is_skipped(self):
        old = os.environ.pop("BENCH_PRIVATE_DIR")
        try:
            os.environ["LLE_CONFIG"] = str(ROOT / "local.example.toml")
            import config
            config.load.cache_clear()
            for name, section in cp.SECTIONS.items():
                self.assertEqual(section(None, 1), [], name)
        finally:
            os.environ["BENCH_PRIVATE_DIR"] = old
            os.environ.pop("LLE_CONFIG", None)
            config.load.cache_clear()


if __name__ == "__main__":
    unittest.main()
