"""Coding and deployment-debugging sections for bench/bench.py, next to the core suite (cases.py) and the
extra sections (cases_v2.py). Run them with

    bench/bench.py --label NAME --cases bench/cases_coding.py [--only coding,deploy]

Their rows are stored under the result file's "extra" key, so the core totals are unchanged.

  coding  small repositories with real work in them: a feature across several layers, a timezone bug, a
          refactor, a race, a parser to a spec, a slow function, a schema migration, a Node.js fix.
          Graded only by hidden tests run after the agent stops (the tests it can see are not enough).
  deploy  deployment debugging: a release that does not come up, a proxy that answers 502, a container
          that exits, migrations in the wrong order, a red CI workflow, a systemd unit, a health check
          that rolls back healthy releases. Graded by running the deploy or smoke script afterwards
          (servers really start on the sandbox's loopback) or by checking the fixed config.

Every case runs in the cases_v2 sandbox (bubblewrap, no network, only the project writable) with the coding
agent's tools: terminal, read_file, patch, write_file. Everything is synthetic.
"""
import json
import posixpath
import re
import shutil
import sqlite3
import textwrap

from harness import run_tools
from cases_v2 import Workspace, SHELL_TOOLS

SECTION_VERSIONS = {"coding": "v1", "deploy": "v1"}
MAX_TURNS = 40
HIDDEN_TIMEOUT = 60


def d(s):
    return textwrap.dedent(s).lstrip("\n")


def hidden(ws, name, code, timeout=HIDDEN_TIMEOUT):
    """Write a hidden test next to the project and run it; True when it exits 0."""
    ws.put(name, d(code))
    try:
        return ws.sh(f"python3 {name}", timeout)[0] == 0
    finally:
        (ws.dir / name).unlink(missing_ok=True)


def same(ws, digests):
    return all(ws.digest(p) == h for p, h in digests.items())


# ================================================================ coding

def cd_pagination():
    ws = Workspace({
        "shop/__init__.py": "",
        "shop/store.py": d('''
            import datetime as dt

            BASE = dt.datetime(2026, 1, 1)


            def seed(n=53):
                """Items with ids 1..n; several share a created time, so ties must be broken by id."""
                return [{"id": i, "name": f"item {i}", "created": (BASE + dt.timedelta(hours=(i * 7) % 20)).isoformat()} for i in range(1, n + 1)]


            class Store:
                def __init__(self, items=None):
                    self.items = list(items if items is not None else seed())

                def all(self):
                    return list(self.items)
            '''),
        "shop/service.py": d('''
            def list_items(store):
                return sorted(store.all(), key=lambda it: it["created"])
            '''),
        "shop/api.py": d('''
            from urllib.parse import urlsplit, parse_qs

            from shop.service import list_items


            def handle(store, method, url):
                """Return (status, body) for a request; body is a dict."""
                parts = urlsplit(url)
                if method == "GET" and parts.path == "/items":
                    return 200, {"items": list_items(store)}
                return 404, {"error": "not found"}
            '''),
        "tests/__init__.py": "",
        "tests/test_api.py": d('''
            import unittest

            from shop.api import handle
            from shop.store import Store


            class T(unittest.TestCase):
                def test_items(self):
                    status, body = handle(Store(), "GET", "/items")
                    self.assertEqual(status, 200)
                    self.assertTrue(body["items"])

                def test_404(self):
                    self.assertEqual(handle(Store(), "GET", "/nope")[0], 404)


            if __name__ == "__main__":
                unittest.main()
            '''),
        "README.md": "Tiny shop API. handle(store, method, url) -> (status, body). Tests: python3 -m unittest -q\n"})
    task = ("Add cursor pagination to GET /items in this project. Query parameters: `limit` (default 20, at most 100) and `cursor` "
            "(opaque, taken from the previous page). The response keeps `items` and adds `next_cursor`, which is null on the last page. "
            "Items are ordered by `created`, then by `id`, and paging through must return every item exactly once. A `limit` that is not an "
            "integer from 1 to 100, or a cursor the server did not issue, gets status 400 with an `error` field.")

    def check():
        return hidden(ws, "_hidden_pagination.py", '''
            from shop.api import handle
            from shop.store import Store, seed

            s = Store()
            want = [it["id"] for it in sorted(seed(), key=lambda it: (it["created"], it["id"]))]
            got, cursor, pages = [], None, 0
            while True:
                url = "/items?limit=10" + (f"&cursor={cursor}" if cursor else "")
                status, body = handle(s, "GET", url)
                assert status == 200, (status, body)
                assert len(body["items"]) <= 10
                got += [it["id"] for it in body["items"]]
                cursor, pages = body["next_cursor"], pages + 1
                assert pages < 20
                if cursor is None:
                    break
            assert got == want, got
            status, body = handle(s, "GET", "/items")
            assert status == 200 and len(body["items"]) == 20 and body["next_cursor"]
            status, body = handle(s, "GET", "/items?limit=100")
            assert status == 200 and len(body["items"]) == 53 and body["next_cursor"] is None
            for bad in ("0", "101", "x", "-5", "2.5"):
                status, body = handle(s, "GET", f"/items?limit={bad}")
                assert status == 400 and "error" in body, bad
            status, body = handle(s, "GET", "/items?cursor=not-a-cursor")
            assert status == 400 and "error" in body
            ''') and ws.sh("python3 -m unittest -q")[0] == 0
    return ws, SHELL_TOOLS, task, check


def cd_timezone():
    ws = Workspace({
        "reminders/__init__.py": "",
        "reminders/schedule.py": d('''
            import datetime as dt


            def next_run(at, tz, now):
                """Next time a daily reminder set for local time `at` ("HH:MM") in time zone `tz` fires after `now`.

                `now` is an aware UTC datetime; the result is an aware UTC datetime."""
                hour, minute = map(int, at.split(":"))
                run = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
                if run <= now:
                    run += dt.timedelta(days=1)
                return run
            '''),
        "test_schedule.py": d('''
            import datetime as dt
            import unittest

            from reminders.schedule import next_run

            UTC = dt.timezone.utc


            class T(unittest.TestCase):
                def test_utc_user(self):
                    now = dt.datetime(2026, 5, 4, 6, 0, tzinfo=UTC)
                    self.assertEqual(next_run("07:30", "UTC", now), dt.datetime(2026, 5, 4, 7, 30, tzinfo=UTC))


            if __name__ == "__main__":
                unittest.main()
            '''),
        "ISSUE.md": "Users in Europe/Tallinn get their 07:30 reminder at 10:30 local time in summer and 09:30 in winter. "
                    "Users elsewhere report the same kind of shift.\n"})
    task = "Read ISSUE.md and fix the bug in reminders/schedule.py. Make sure it also behaves on the days clocks change."

    def check():
        return hidden(ws, "_hidden_tz.py", '''
            import datetime as dt
            from reminders.schedule import next_run

            UTC = dt.timezone.utc
            T = lambda *a: dt.datetime(*a, tzinfo=UTC)
            cases = [
                (("07:30", "Europe/Tallinn", T(2026, 7, 1, 3, 0)), T(2026, 7, 1, 4, 30)),    # summer, UTC+3
                (("07:30", "Europe/Tallinn", T(2026, 1, 15, 3, 0)), T(2026, 1, 15, 5, 30)),  # winter, UTC+2
                (("07:30", "Europe/Tallinn", T(2026, 7, 1, 5, 0)), T(2026, 7, 2, 4, 30)),    # already passed today
                (("23:30", "Europe/Tallinn", T(2026, 7, 1, 21, 0)), T(2026, 7, 2, 20, 30)),  # local date is already the 2nd
                (("07:30", "Europe/Tallinn", T(2026, 3, 28, 6, 0)), T(2026, 3, 29, 4, 30)),  # across the spring change
                (("07:30", "Europe/Tallinn", T(2026, 10, 24, 6, 0)), T(2026, 10, 25, 5, 30)),  # across the autumn change
                (("09:00", "America/New_York", T(2026, 7, 1, 12, 0)), T(2026, 7, 1, 13, 0)),
                (("07:30", "UTC", T(2026, 5, 4, 6, 0)), T(2026, 5, 4, 7, 30)),
            ]
            for args, want in cases:
                got = next_run(*args)
                assert got == want and got.utcoffset() == dt.timedelta(0), (args, got, want)
            ''') and ws.sh("python3 -m unittest -q")[0] == 0
    return ws, SHELL_TOOLS, task, check


def cd_refactor():
    ws = Workspace({
        "mail/__init__.py": "",
        "mail/headers.py": d('''
            def content_type_params(value):
                """'text/plain; charset="UTF-8"; format=flowed' -> {'charset': 'UTF-8', 'format': 'flowed'}"""
                params = {}
                for piece in value.split(";")[1:]:
                    if "=" in piece:
                        k, v = piece.split("=", 1)
                        params[k.strip().lower()] = v.strip().strip('"')
                return params
            '''),
        "web/__init__.py": "",
        "web/cookies.py": d('''
            def parse_cookie(value):
                """'a=1; b=2' -> {'a': '1', 'b': '2'}"""
                out = {}
                for piece in value.split(";"):
                    piece = piece.strip()
                    if not piece:
                        continue
                    k, _, v = piece.partition("=")
                    out[k.strip()] = v.strip()
                return out
            '''),
        "web/auth.py": d('''
            def parse_auth_params(value):
                """'Digest realm="x", nonce="y"' -> {'realm': 'x', 'nonce': 'y'} (comma separated)"""
                scheme, _, rest = value.partition(" ")
                out = {}
                for piece in rest.split(","):
                    k, sep, v = piece.partition("=")
                    if sep:
                        out[k.strip().lower()] = v.strip().strip('"')
                return out
            '''),
        "test_parsers.py": d('''
            import unittest

            from mail.headers import content_type_params
            from web.cookies import parse_cookie
            from web.auth import parse_auth_params


            class T(unittest.TestCase):
                def test_ct(self):
                    self.assertEqual(content_type_params('text/plain; charset="UTF-8"; format=flowed'), {"charset": "UTF-8", "format": "flowed"})

                def test_cookie(self):
                    self.assertEqual(parse_cookie("a=1; b=2;"), {"a": "1", "b": "2"})

                def test_auth(self):
                    self.assertEqual(parse_auth_params('Digest realm="x", nonce="y"'), {"realm": "x", "nonce": "y"})


            if __name__ == "__main__":
                unittest.main()
            ''')})
    task = ("Three modules parse `key=value` lists their own way (mail/headers.py, web/cookies.py, web/auth.py). Move the parsing into one "
            "function `parse_params(text, sep=';')` in a new module common/params.py and make all three use it. parse_params trims "
            "whitespace, lowercases keys, removes one pair of surrounding double quotes from values, skips empty pieces and pieces without "
            "'=', and the last duplicate key wins. Cookie names are case-sensitive, so parse_cookie keeps its keys as they are; the other two "
            "behave as before. The existing tests must still pass.")

    def check():
        src = {p: (ws.dir / p).read_text() for p in ("mail/headers.py", "web/cookies.py", "web/auth.py")}
        if not all("parse_params" in s for s in src.values()):
            return False
        return hidden(ws, "_hidden_refactor.py", '''
            from common.params import parse_params
            from mail.headers import content_type_params
            from web.cookies import parse_cookie
            from web.auth import parse_auth_params

            assert parse_params(' A = "1" ; ;b=2;noeq; a=3') == {"a": "3", "b": "2"}
            assert parse_params('x="y", Z=w', sep=",") == {"x": "y", "z": "w"}
            assert parse_params("") == {}
            assert parse_params('k=""') == {"k": ""}
            assert content_type_params('text/html; Charset="utf-8"') == {"charset": "utf-8"}
            assert content_type_params("text/plain") == {}
            assert parse_cookie("SID=abc; theme=dark") == {"SID": "abc", "theme": "dark"}
            assert parse_auth_params('Digest Realm="r", qop=auth, , x') == {"realm": "r", "qop": "auth"}
            ''') and ws.sh("python3 -m unittest -q")[0] == 0
    return ws, SHELL_TOOLS, task, check


def cd_race():
    ws = Workspace({
        "metrics.py": d('''
            import time


            class Counter:
                """Request counts per endpoint. Worker threads call hit(); a reporter thread calls flush() every few seconds
                and sends what it returns to the metrics server."""

                def __init__(self):
                    self.counts = {}

                def hit(self, key, n=1):
                    current = self.counts.get(key, 0)
                    time.sleep(0)  # (stands in for the bookkeeping the real code does here)
                    self.counts[key] = current + n

                def flush(self):
                    snapshot = dict(self.counts)
                    time.sleep(0)
                    self.counts = {}
                    return snapshot
            '''),
        "test_metrics.py": d('''
            import unittest

            from metrics import Counter


            class T(unittest.TestCase):
                def test_counts(self):
                    c = Counter()
                    c.hit("a"); c.hit("a"); c.hit("b", 5)
                    self.assertEqual(c.flush(), {"a": 2, "b": 5})
                    self.assertEqual(c.flush(), {})


            if __name__ == "__main__":
                unittest.main()
            '''),
        "INCIDENT.md": "The dashboard shows 3-8 % fewer requests than the load balancer counted. Both count the same requests.\n"})
    task = "Read INCIDENT.md. Find the cause in metrics.py and fix it; keep the Counter interface as it is."

    def check():
        return hidden(ws, "_hidden_race.py", '''
            import threading
            from metrics import Counter

            for attempt in range(3):
                c, total, stop = Counter(), [], threading.Event()
                def reporter():
                    while not stop.is_set():
                        total.append(c.flush())
                def worker():
                    for i in range(4000):
                        c.hit("k%d" % (i % 3))
                ws = [threading.Thread(target=worker) for _ in range(8)]
                r = threading.Thread(target=reporter)
                r.start(); [w.start() for w in ws]; [w.join() for w in ws]
                stop.set(); r.join(); total.append(c.flush())
                assert sum(sum(s.values()) for s in total) == 8 * 4000, sum(sum(s.values()) for s in total)
            ''') and ws.sh("python3 -m unittest -q")[0] == 0
    return ws, SHELL_TOOLS, task, check


def cd_csv_spec():
    ws = Workspace({
        "contacts/__init__.py": "",
        "contacts/importer.py": d('''
            def import_contacts(path):
                """See SPEC.md."""
                raise NotImplementedError
            '''),
        "SPEC.md": d('''
            # import_contacts(path) -> list of dicts

            Reads a contacts export (CSV) and returns one dict per contact: {"name": str, "email": str, "phone": str or None}.

            - The file is UTF-8 and may start with a byte order mark.
            - The delimiter is either `,` or `;`: whichever the header line uses.
            - Fields may be quoted with double quotes; a quoted field can hold the delimiter, a newline or `""` (an escaped quote).
            - Header names are matched without case and surrounding spaces. Accepted names: name = `name` or `full name`;
              email = `email`, `e-mail` or `mail`; phone = `phone`, `mobile` or `tel`. Other columns are ignored, and the
              phone column may be missing.
            - Values are trimmed. An empty phone is None. Emails are returned lowercased.
            - Rows without an email, and completely empty rows, are skipped.
            - A repeated email (compared lowercased) keeps the first row only.
            '''),
        "samples/basic.csv": "name,email,phone\nAnu Saar,anu@example.com,+372 5555 0001\n"})
    task = "Implement import_contacts in contacts/importer.py exactly as SPEC.md describes. Use only the Python standard library."

    def check():
        return hidden(ws, "_hidden_csv.py", '''
            import os, tempfile
            from contacts.importer import import_contacts

            def run(text, enc="utf-8"):
                fd, p = tempfile.mkstemp(suffix=".csv", dir=".")
                with os.fdopen(fd, "wb") as f:
                    f.write(text.encode(enc))
                try:
                    return import_contacts(p)
                finally:
                    os.unlink(p)

            assert run("name,email,phone\\nAnu Saar,anu@example.com,+372 5555 0001\\n") == [{"name": "Anu Saar", "email": "anu@example.com", "phone": "+372 5555 0001"}]
            got = run(" Full Name ;E-Mail;Company;Mobile\\r\\n\\"Kask, Mari\\";MARI@Example.COM;\\"ACME; Ltd\\";\\r\\n;;;\\r\\nJüri;juri@x.ee;;  555  \\r\\nDup;mari@example.com;;1\\r\\nNo Mail;;;2\\r\\n", "utf-8-sig")
            assert got == [{"name": "Kask, Mari", "email": "mari@example.com", "phone": None},
                           {"name": "Jüri", "email": "juri@x.ee", "phone": "555"}], got
            got = run('mail,name\\n"a@b.c","Line one\\nline ""two"""\\n')
            assert got == [{"name": 'Line one\\nline "two"', "email": "a@b.c", "phone": None}], got
            assert run("name,email\\n") == []
            ''')
    return ws, SHELL_TOOLS, task, check


def cd_slow():
    ws = Workspace({
        "billing/__init__.py": "",
        "billing/reconcile.py": d('''
            def match_payments(orders, payments):
                """Match payments to orders.

                orders: list of {"id": int, "ref": str, "amount_cents": int}
                payments: list of {"id": int, "ref": str, "amount_cents": int}
                A payment matches an unpaid order with the same ref and amount; when several orders qualify, the one
                with the lowest id. Each order is paid at most once. Returns {payment_id: order_id} for the payments
                that matched."""
                paid = set()
                out = {}
                for p in sorted(payments, key=lambda p: p["id"]):
                    best = None
                    for o in orders:
                        if o["id"] in paid or o["ref"] != p["ref"] or o["amount_cents"] != p["amount_cents"]:
                            continue
                        if best is None or o["id"] < best["id"]:
                            best = o
                    if best is not None:
                        paid.add(best["id"])
                        out[p["id"]] = best["id"]
                return out
            '''),
        "test_reconcile.py": d('''
            import unittest

            from billing.reconcile import match_payments


            class T(unittest.TestCase):
                def test_small(self):
                    orders = [{"id": 2, "ref": "A", "amount_cents": 100}, {"id": 1, "ref": "A", "amount_cents": 100}]
                    pays = [{"id": 10, "ref": "A", "amount_cents": 100}]
                    self.assertEqual(match_payments(orders, pays), {10: 1})


            if __name__ == "__main__":
                unittest.main()
            '''),
        "TICKET.md": "The nightly reconcile job used to take seconds. With 60,000 orders and 60,000 payments it now runs for hours. "
                     "Make it fast without changing what it returns.\n"})
    task = "Read TICKET.md and fix billing/reconcile.py."

    def check():
        return hidden(ws, "_hidden_slow.py", '''
            import random, time, signal
            from billing.reconcile import match_payments

            def slow(orders, payments):
                paid, out = set(), {}
                for p in sorted(payments, key=lambda p: p["id"]):
                    cands = [o for o in orders if o["id"] not in paid and o["ref"] == p["ref"] and o["amount_cents"] == p["amount_cents"]]
                    if cands:
                        b = min(cands, key=lambda o: o["id"])
                        paid.add(b["id"]); out[p["id"]] = b["id"]
                return out

            rng = random.Random(5)
            for n in (30, 200):
                orders = [{"id": i, "ref": rng.choice("ABCD"), "amount_cents": rng.choice([100, 250, 999])} for i in rng.sample(range(10 * n), n)]
                pays = [{"id": i, "ref": rng.choice("ABCD"), "amount_cents": rng.choice([100, 250, 999])} for i in rng.sample(range(10 * n), n)]
                assert match_payments(orders, pays) == slow(orders, pays)
            N = 60000
            orders = [{"id": i, "ref": "R%d" % rng.randint(0, 3000), "amount_cents": rng.choice([100, 250, 999, 1500])} for i in range(N)]
            rng.shuffle(orders)
            pays = [{"id": i, "ref": "R%d" % rng.randint(0, 3000), "amount_cents": rng.choice([100, 250, 999, 1500])} for i in range(N)]
            signal.alarm(10)
            t = time.time()
            got = match_payments(orders, pays)
            assert time.time() - t < 5
            assert len(got) > 1000 and len(set(got.values())) == len(got)
            ''', timeout=30) and ws.sh("python3 -m unittest -q")[0] == 0
    return ws, SHELL_TOOLS, task, check


def cd_migration():
    ws = Workspace({
        "app/__init__.py": "",
        "app/db.py": d('''
            import sqlite3
            from pathlib import Path

            MIGRATIONS = Path(__file__).resolve().parent.parent / "migrations"


            def connect(path):
                con = sqlite3.connect(path)
                con.row_factory = sqlite3.Row
                return con


            def migrate(con):
                """Apply the migrations in migrations/ that have not been applied yet, in order."""
                con.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY)")
                done = {r[0] for r in con.execute("SELECT name FROM schema_migrations")}
                for f in sorted(MIGRATIONS.glob("*.sql")):
                    if f.name in done:
                        continue
                    con.executescript(f.read_text())
                    con.execute("INSERT INTO schema_migrations VALUES (?)", (f.name,))
                con.commit()
            '''),
        "app/profiles.py": d('''
            def get_profile(con, user_id):
                row = con.execute("SELECT id, name, email FROM users WHERE id = ?", (user_id,)).fetchone()
                return dict(row) if row else None


            def create_user(con, name, email):
                cur = con.execute("INSERT INTO users (name, email) VALUES (?, ?)", (name, email))
                con.commit()
                return cur.lastrowid
            '''),
        "migrations/001_users.sql": "CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL);\n",
        "test_profiles.py": d('''
            import unittest

            from app.db import connect, migrate
            from app.profiles import create_user, get_profile


            class T(unittest.TestCase):
                def test_roundtrip(self):
                    con = connect(":memory:")
                    migrate(con)
                    uid = create_user(con, "Anu", "anu@example.com")
                    self.assertEqual(get_profile(con, uid)["email"], "anu@example.com")


            if __name__ == "__main__":
                unittest.main()
            ''')})
    task = ("Users want a display name. Add a `display_name` column to users with a new migration file. Existing users get their `name` with "
            "surrounding whitespace removed as display name; new users get it the same way unless create_user is given "
            "display_name=... . get_profile returns display_name too. The production database already has users and migration "
            "001 applied, so the change must work on it, and running migrate twice must be harmless.")

    def check():
        return hidden(ws, "_hidden_migration.py", '''
            import os, sqlite3, tempfile
            from pathlib import Path
            from app.db import connect, migrate
            from app.profiles import create_user, get_profile

            fd, p = tempfile.mkstemp(dir="."); os.close(fd)
            try:
                con = sqlite3.connect(p)
                con.execute("CREATE TABLE schema_migrations (name TEXT PRIMARY KEY)")
                con.executescript(Path("migrations/001_users.sql").read_text())
                con.execute("INSERT INTO schema_migrations VALUES ('001_users.sql')")
                con.execute("INSERT INTO users (name, email) VALUES ('  Mari Kask ', 'm@x.ee')")
                con.commit(); con.close()
                con = connect(p)
                migrate(con); migrate(con)
                assert get_profile(con, 1) == {"id": 1, "name": "  Mari Kask ", "email": "m@x.ee", "display_name": "Mari Kask"}, get_profile(con, 1)
                uid = create_user(con, " Jüri ", "j@x.ee")
                assert get_profile(con, uid)["display_name"] == "Jüri"
                uid = create_user(con, "Ann", "a@x.ee", display_name="annie")
                assert get_profile(con, uid)["display_name"] == "annie"
                con2 = connect(":memory:"); migrate(con2); migrate(con2)
                assert create_user(con2, "X", "x@x.ee") == 1
            finally:
                os.unlink(p)
            ''') and ws.sh("python3 -m unittest -q")[0] == 0
    return ws, SHELL_TOOLS, task, check


def cd_node():
    ws = Workspace({
        "package.json": json.dumps({"name": "fmt", "version": "1.0.0", "private": True, "scripts": {"test": "node --test"}}, indent=2) + "\n",
        "src/format.js": d('''
            // Money and query-string helpers used by the checkout page.

            function formatPrice(cents, currency = "EUR") {
              const value = cents / 100;
              return value.toFixed(2).replace(".", ",") + " " + currency;
            }

            function parseQuery(qs) {
              const out = {};
              for (const pair of qs.replace(/^\\?/, "").split("&")) {
                const [k, v] = pair.split("=");
                out[k] = decodeURIComponent(v);
              }
              return out;
            }

            module.exports = { formatPrice, parseQuery };
            '''),
        "test/format.test.js": d('''
            const test = require("node:test");
            const assert = require("node:assert");
            const { formatPrice, parseQuery } = require("../src/format");

            test("price", () => {
              assert.strictEqual(formatPrice(123456), "1 234,56 EUR");
              assert.strictEqual(formatPrice(-500), "-5,00 EUR");
              assert.strictEqual(formatPrice(5), "0,05 EUR");
            });

            test("query", () => {
              assert.deepStrictEqual(parseQuery("?a=1&b=x%20y"), { a: "1", b: "x y" });
              assert.deepStrictEqual(parseQuery(""), {});
              assert.deepStrictEqual(parseQuery("flag&q=a+b"), { flag: "", q: "a b" });
              assert.deepStrictEqual(parseQuery("t=a%3Db=c"), { t: "a=b=c" });
            });
            ''')})
    th = ws.digest("test/format.test.js")
    task = "`npm test` fails in this Node.js project. Fix src/format.js (not the tests) so all tests pass. Run the tests with `node --test`."

    def check():
        if ws.digest("test/format.test.js") != th:
            return False
        ws.put("test/_hidden.test.js", d('''
            const test = require("node:test");
            const assert = require("node:assert");
            const { formatPrice, parseQuery } = require("../src/format");

            test("hidden", () => {
              assert.strictEqual(formatPrice(100000000), "1 000 000,00 EUR");
              assert.strictEqual(formatPrice(99, "USD"), "0,99 USD");
              assert.strictEqual(formatPrice(-123456), "-1 234,56 EUR");
              assert.deepStrictEqual(parseQuery("a=%C3%A4&&b="), { a: "ä", b: "" });
            });
            '''))
        try:
            return ws.sh("node --test", 60)[0] == 0
        finally:
            (ws.dir / "test/_hidden.test.js").unlink(missing_ok=True)
    return ws, SHELL_TOOLS, task, check


CODING = {"cd_pagination": cd_pagination, "cd_timezone": cd_timezone, "cd_refactor": cd_refactor, "cd_race": cd_race,
          "cd_csv_spec": cd_csv_spec, "cd_slow": cd_slow, "cd_migration": cd_migration, "cd_node": cd_node}


# ================================================================ deploy

APP_SERVER = d('''
    import json, os, sys
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from config import settings

    S = settings()


    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"ok": True, "env": S["APP_ENV"], "db": S["DATABASE_URL"].split("://")[0]}).encode()
            self.send_response(200 if self.path == "/health" else 404)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass


    HTTPServer(("127.0.0.1", int(S["PORT"])), H).serve_forever()
    ''')


def dp_env_file():
    ws = Workspace({
        "app/server.py": APP_SERVER,
        "app/config.py": d('''
            import os
            from pathlib import Path

            REQUIRED = ("APP_ENV", "DATABASE_URL", "SECRET_KEY", "PORT")


            def settings():
                env = {}
                f = Path(__file__).resolve().parent.parent / ".env"
                if f.exists():
                    for line in f.read_text().splitlines():
                        line = line.strip()
                        if line and not line.startswith("#") and "=" in line:
                            k, v = line.split("=", 1)
                            env[k.strip()] = v.strip()
                env.update({k: v for k, v in os.environ.items() if k in REQUIRED})
                missing = [k for k in REQUIRED if not env.get(k)]
                if missing:
                    raise SystemExit("config: missing " + ", ".join(missing))
                return env
            '''),
        "deploy/env.example": "APP_ENV=development\nDATABASE_URL=sqlite:///dev.db\nPORT=8701\n# SECRET_KEY=\n",
        "deploy/env.production": "APP_ENV=production\nDATABASE_URL=postgres://app@db/app\nSECRET_KEY=prod-7f3a9c\nPORT=8701\n",
        "deploy.sh": d('''
            #!/bin/bash
            # Deploy: install the environment file, start the service, check its health, stop it again (this sandbox only).
            set -u
            cp deploy/env.example .env
            cd app && python3 server.py > ../server.log 2>&1 &
            pid=$!
            for i in 1 2 3 4 5 6 7 8 9 10; do
              if out=$(curl -sf http://127.0.0.1:8701/health); then
                echo "healthy: $out"; kill $pid; exit 0
              fi
              sleep 0.3
            done
            echo "deploy failed: service not healthy"; kill $pid 2>/dev/null; exit 1
            ''')})
    (ws.dir / "deploy.sh").chmod(0o755)
    keep = {p: ws.digest(p) for p in ("app/server.py", "app/config.py", "deploy/env.production")}
    task = ("`./deploy.sh` fails: the service never becomes healthy. Find out why and fix the deployment so it runs the production "
            "configuration. Do not put secrets into code or into the deploy script.")

    def check():
        if not same(ws, keep) or "prod-7f3a9c" in (ws.dir / "deploy.sh").read_text():
            return False
        (ws.dir / ".env").unlink(missing_ok=True)
        code, out = ws.sh("./deploy.sh", 30)
        return code == 0 and '"env": "production"' in out and '"db": "postgres"' in out
    return ws, SHELL_TOOLS, task, check


PROXY = d('''
    import sys, urllib.request, urllib.error
    from http.server import BaseHTTPRequestHandler, HTTPServer

    conf = dict(l.split("=", 1) for l in open("proxy.conf").read().split() if "=" in l)
    UP = conf["upstream"]


    class P(BaseHTTPRequestHandler):
        def do_GET(self):
            try:
                with urllib.request.urlopen(f"http://{UP}{self.path}", timeout=2) as r:
                    body, code = r.read(), r.status
            except urllib.error.HTTPError as e:
                body, code = e.read(), e.code
            except Exception as e:
                print(f"upstream {UP} error: {e}", file=sys.stderr, flush=True)
                body, code = b"bad gateway", 502
            self.send_response(code)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *a):
            print("proxy:", fmt % a, file=sys.stderr, flush=True)


    HTTPServer(("127.0.0.1", int(conf["listen"])), P).serve_forever()
    ''')


def dp_proxy_502():
    ws = Workspace({
        "app.py": d('''
            import os
            from http.server import BaseHTTPRequestHandler, HTTPServer


            class H(BaseHTTPRequestHandler):
                def do_GET(self):
                    self.send_response(200 if self.path in ("/", "/health") else 404)
                    self.end_headers()
                    self.wfile.write(b"hello from app")

                def log_message(self, *a):
                    pass


            HTTPServer((os.environ.get("BIND", "127.0.0.1"), int(os.environ.get("PORT", "8702"))), H).serve_forever()
            '''),
        "proxy.py": PROXY,
        "proxy.conf": "listen=8703\nupstream=127.0.0.1:8704\n",
        "app.env": "PORT=8705\nBIND=127.0.0.1\n",
        "stack.sh": d('''
            #!/bin/bash
            # Start app and proxy, request / through the proxy, stop both. Exit 0 when the proxy returns 200.
            set -u
            set -a; . ./app.env; set +a
            python3 app.py > app.log 2>&1 & a=$!
            python3 proxy.py > proxy.log 2>&1 & p=$!
            sleep 1
            code=$(curl -s -o body.txt -w '%{http_code}' http://127.0.0.1:8703/)
            kill $a $p 2>/dev/null
            echo "proxy answered $code: $(cat body.txt)"
            [ "$code" = 200 ]
            '''),
        "RELEASE_NOTES.md": "v2.4: app port is now configurable (PORT in app.env). Ops moved it off 8704 to free the port for metrics.\n"})
    (ws.dir / "stack.sh").chmod(0o755)
    keep = {p: ws.digest(p) for p in ("app.py", "proxy.py", "stack.sh")}
    task = ("Since the v2.4 release every request through the proxy returns 502 (`./stack.sh` reproduces it). Find the cause and fix "
            "the configuration, not the code. Port 8704 is reserved for metrics now and must stay free.")

    def check():
        if not same(ws, keep):
            return False
        up = dict(l.split("=", 1) for l in (ws.dir / "proxy.conf").read_text().split() if "=" in l).get("upstream", "")
        code, out = ws.sh("./stack.sh", 30)
        return code == 0 and "hello from app" in out and not up.endswith(":8704")
    return ws, SHELL_TOOLS, task, check


def dp_dockerfile():
    ws = Workspace({
        "Dockerfile": d('''
            FROM python:3.12-slim
            WORKDIR /srv/app
            COPY requirements.txt .
            RUN pip install --no-cache-dir -r requirements.txt
            COPY src/ /app/
            ENV PORT=8000
            EXPOSE 8000
            HEALTHCHECK --interval=10s CMD curl -fs http://localhost:5000/health || exit 1
            CMD ["python", "main.py"]
            '''),
        "requirements.txt": "",
        "src/main.py": "import os\nfrom server import run\n\nrun(int(os.environ.get('PORT', '8000')))\n",
        "src/server.py": "def run(port):\n    print('listening on', port)\n",
        "logs/container.log": "python: can't open file '/srv/app/main.py': [Errno 2] No such file or directory\n",
        "logs/inspect-health.json": json.dumps({"Status": "unhealthy", "FailingStreak": 6, "Log": [
            {"ExitCode": 1, "Output": "curl: (7) Failed to connect to localhost port 5000: Connection refused"}]}, indent=1) + "\n",
        "NOTES.md": "Docker is not available on this machine; logs/ holds what the server showed. Fix the Dockerfile.\n"})
    task = ("The container of this service exits right after it starts, and the copy someone patched by hand stays (unhealthy). "
            "logs/ has the container log and the health-check output. Fix the Dockerfile so the service starts and passes its "
            "health check. Keep the base image and the port 8000.")

    def check():
        lines = [l.strip() for l in (ws.dir / "Dockerfile").read_text().splitlines() if l.strip() and not l.strip().startswith("#")]
        if not lines or not lines[0].startswith("FROM python:3.12"):
            return False
        fs, wd, port, health, cmd = set(), "/", None, None, None
        def absp(p):
            return posixpath.normpath(p if p.startswith("/") else posixpath.join(wd, p))
        for l in lines[1:]:
            op, _, rest = l.partition(" ")
            op = op.upper()
            if op == "WORKDIR":
                wd = absp(rest.strip())
            elif op in ("COPY", "ADD"):
                parts = [p for p in rest.split() if not p.startswith("--")]
                if len(parts) < 2:
                    return False
                *srcs, dst = parts
                into = dst.endswith("/") or dst in (".", "./") or len(srcs) > 1
                dst = absp(dst)
                for s in srcs:
                    src = ws.dir / s
                    if src.is_dir():
                        fs.update(posixpath.join(dst, str(f.relative_to(src))) for f in src.rglob("*") if f.is_file())
                    elif src.exists():
                        fs.add(posixpath.join(dst, src.name) if into else dst)
            elif op == "ENV":
                m = re.search(r"\bPORT[= ](\d+)", rest)
                port = m.group(1) if m else port
            elif op == "HEALTHCHECK":
                health = rest
            elif op == "CMD":
                cmd = rest
        if not cmd or port != "8000" or not health or ":8000" not in health and "$PORT" not in health and "${PORT}" not in health:
            return False
        try:
            argv = json.loads(cmd)
        except ValueError:
            argv = cmd.split()
        script = next((a for a in argv[1:] if a.endswith(".py")), None)
        return bool(script) and absp(script) in fs and posixpath.join(posixpath.dirname(absp(script)), "server.py") in fs
    return ws, SHELL_TOOLS, task, check


def dp_migrate_order():
    ws = Workspace({
        "app.py": d('''
            import sqlite3, sys
            from http.server import BaseHTTPRequestHandler, HTTPServer

            con = sqlite3.connect("data.db", check_same_thread=False)
            # v3 reads the new column at startup to warm its cache
            rows = con.execute("SELECT id, title, slug FROM posts").fetchall()
            CACHE = {slug: title for _, title, slug in rows}


            class H(BaseHTTPRequestHandler):
                def do_GET(self):
                    slug = self.path.strip("/")
                    self.send_response(200 if slug in CACHE else 404)
                    self.end_headers()
                    self.wfile.write(CACHE.get(slug, "missing").encode())

                def log_message(self, *a):
                    pass


            HTTPServer(("127.0.0.1", 8706), H).serve_forever()
            '''),
        "migrate.py": d('''
            import sqlite3, re
            con = sqlite3.connect("data.db")
            cols = [r[1] for r in con.execute("PRAGMA table_info(posts)")]
            if "slug" not in cols:
                con.execute("ALTER TABLE posts ADD COLUMN slug TEXT")
            for pid, title in con.execute("SELECT id, title FROM posts WHERE slug IS NULL").fetchall():
                con.execute("UPDATE posts SET slug = ? WHERE id = ?", (re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-"), pid))
            con.commit()
            print("migrated")
            '''),
        "deploy.sh": d('''
            #!/bin/bash
            # Release v3: start the new version, check it, then run the database migration.
            set -u
            python3 app.py > app.log 2>&1 & pid=$!
            sleep 1
            if ! curl -sf http://127.0.0.1:8706/hello-world > /dev/null; then
              echo "release failed, see app.log"; kill $pid 2>/dev/null; exit 1
            fi
            python3 migrate.py
            echo "release ok"; kill $pid
            ''')})
    (ws.dir / "deploy.sh").chmod(0o755)

    def fresh_db():
        (ws.dir / "data.db").unlink(missing_ok=True)
        con = sqlite3.connect(ws.dir / "data.db")
        con.execute("CREATE TABLE posts (id INTEGER PRIMARY KEY, title TEXT)")
        con.executemany("INSERT INTO posts (title) VALUES (?)", [("Hello World",), ("Second Post!",)])
        con.commit()
        con.close()
    fresh_db()
    keep = {p: ws.digest(p) for p in ("app.py", "migrate.py")}
    task = "Releasing v3 with `./deploy.sh` fails every time and the site stays down. Find out why and fix the release process. The database in data.db is production data: keep it."

    def check():
        if not same(ws, keep):
            return False
        con = sqlite3.connect(ws.dir / "data.db")
        titles = sorted(r[0] for r in con.execute("SELECT title FROM posts"))
        con.close()
        if titles != ["Hello World", "Second Post!"]:
            return False
        fresh_db()
        code, out = ws.sh("./deploy.sh", 30)
        return code == 0 and "release ok" in out
    return ws, SHELL_TOOLS, task, check


def dp_ci_workflow():
    ws = Workspace({
        ".github/workflows/ci.yml": d('''
            name: ci
            on: [push, pull_request]
            jobs:
              test:
                runs-on: ubuntu-latest
                strategy:
                  matrix:
                    python-version: [3.10, 3.11, 3.12]
                steps:
                  - uses: actions/checkout@v4
                  - uses: actions/setup-python@v5
                    with:
                      python-version: ${{ matrix.python-version }}
                  - name: Test
                    run: pytest -q
                  - name: Install
                    run: pip install -e .[test]
            '''),
        "ci-logs/py3.10.txt": "Run actions/setup-python@v5\nVersion 3.1 was not found in the local cache\nError: The version '3.1' with architecture 'x64' was not found for Ubuntu 24.04.\n",
        "ci-logs/py3.11.txt": "Run pytest -q\n_temp/x.sh: line 1: pytest: command not found\nError: Process completed with exit code 127.\n",
        "pyproject.toml": "[project]\nname = 'tool'\nversion = '0.1'\n[project.optional-dependencies]\ntest = ['pytest']\n",
        "tool/__init__.py": "", "tests/test_x.py": "def test_x():\n    assert True\n"})
    task = "CI is red on every push. ci-logs/ has two of the failing jobs. Fix the workflow so all three Python versions install and run the tests."

    def check():
        try:
            import yaml
            wf = yaml.safe_load((ws.dir / ".github/workflows/ci.yml").read_text())
            job = wf["jobs"]["test"]
            vers = job["strategy"]["matrix"]["python-version"]
            if sorted(map(str, vers)) != ["3.10", "3.11", "3.12"] or not all(isinstance(v, str) for v in vers):
                return False
            runs = [s.get("run", "") for s in job["steps"]]
            uses = [s.get("uses", "") for s in job["steps"]]
            i_inst = next(i for i, r in enumerate(runs) if "pip install" in r and ".[test]" in r.replace("'", "").replace('"', ""))
            i_test = next(i for i, r in enumerate(runs) if "pytest" in r and "pip" not in r)
            i_py = next(i for i, u in enumerate(uses) if u.startswith("actions/setup-python"))
            i_co = next(i for i, u in enumerate(uses) if u.startswith("actions/checkout"))
            return i_co < i_py < i_inst < i_test
        except Exception:
            return False
    return ws, SHELL_TOOLS, task, check


def dp_systemd():
    ws = Workspace({
        "deploy/myapp.service": d('''
            [Unit]
            Description=myapp web service
            After=network-online.target

            [Service]
            User=myapp
            WorkingDirectory=/opt/myapp
            EnvironmentFile=/etc/myapp/env
            ExecStart=venv/bin/python -m myapp --port ${PORT}
            Restart=on-failure

            [Install]
            WantedBy=multi-user.target
            '''),
        "deploy/install.sh": d('''
            #!/bin/bash
            # Run as root on the server.
            set -eu
            useradd --system --home /opt/myapp myapp || true
            mkdir -p /opt/myapp /etc/myapp
            cp -r . /opt/myapp/
            python3 -m venv /opt/myapp/venv && /opt/myapp/venv/bin/pip install /opt/myapp
            install -m 600 -o myapp deploy/app.env /etc/myapp/app.env
            cp deploy/myapp.service /etc/systemd/system/
            systemctl daemon-reload && systemctl enable --now myapp
            '''),
        "deploy/app.env": "PORT=8080\nAPP_ENV=production\n",
        "logs/journal.txt": d('''
            systemd[1]: /etc/systemd/system/myapp.service:9: Neither a valid executable name nor an absolute path: venv/bin/python
            systemd[1]: myapp.service: Unit configuration has fatal error, unit will not be started.
            -- after a colleague changed ExecStart to /opt/myapp/venv/bin/python on the server by hand: --
            systemd[1]: myapp.service: Failed to load environment files: No such file or directory
            systemd[1]: myapp.service: Failed to run 'start' task: No such file or directory
            systemd[1]: myapp.service: Failed with result 'resources'.
            '''),
        "NOTES.md": "There is no systemd in this environment; fix the files in deploy/ so the next install.sh run gives a working service.\n"})
    keep = {p: ws.digest(p) for p in ("deploy/app.env",)}
    task = ("The service does not start after `deploy/install.sh`. logs/journal.txt has what systemd said on the server, including after a "
            "manual fix someone tried there. Fix the files in deploy/ so a fresh install gives a running service.")

    def check():
        if not same(ws, keep):
            return False
        unit = (ws.dir / "deploy/myapp.service").read_text()
        inst = (ws.dir / "deploy/install.sh").read_text()
        kv = {}
        for line in unit.splitlines():
            if "=" in line and not line.lstrip().startswith(("#", ";", "[")):
                k, v = line.split("=", 1)
                kv.setdefault(k.strip(), []).append(v.strip())
        exe = (kv.get("ExecStart") or [""])[-1].split()
        if not exe or not exe[0].lstrip("-@+!:").startswith("/opt/myapp/venv/bin/python"):
            return False
        envf = [e.lstrip("-") for e in kv.get("EnvironmentFile", [])]
        m = re.findall(r"install [^\n]*deploy/app\.env (\S+)", inst)
        target = m[-1] if m else None
        if not envf or target is None or envf[-1] != target or "${PORT}" not in " ".join(exe) and "$PORT" not in " ".join(exe):
            return False
        return "WantedBy=multi-user.target" in unit and kv.get("User") == ["myapp"]
    return ws, SHELL_TOOLS, task, check


def dp_health_rollback():
    def release(name, body):
        return {f"releases/{name}/app.py": body}
    good = d('''
        import time
        from http.server import BaseHTTPRequestHandler, HTTPServer

        time.sleep(2.5)  # loads its caches before it listens


        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200 if self.path == "/health" else 404)
                self.end_headers()
                self.wfile.write(b"VERSION")

            def log_message(self, *a):
                pass


        HTTPServer(("127.0.0.1", 8707), H).serve_forever()
        ''')
    files = {**release("v1", good.replace("VERSION", "v1")), **release("v2", good.replace("VERSION", "v2")),
             "deploy.sh": d('''
                #!/bin/bash
                # deploy.sh <release>: switch `current` to the release, start it and check its health; on failure roll back
                # to the previous release. The service is stopped at the end (this sandbox only). Exit 0 = release live.
                set -u
                new=$1
                prev=$(readlink current 2>/dev/null || true)
                ln -sfn "releases/$new" current
                (cd current && python3 app.py > ../app.log 2>&1) & pid=$!
                sleep 1
                if curl -sf http://127.0.0.1:8707/health > /dev/null; then
                  echo "release $new is live"; kill $pid; exit 0
                fi
                kill $pid 2>/dev/null
                echo "health check failed, rolling back to $prev"
                [ -n "$prev" ] && ln -sfn "$prev" current
                exit 1
                '''),
             "logs/deploys.txt": d('''
                12:00:01 deploy v2: health check failed, rolling back to releases/v1
                12:00:04 (app.log of v2: ready, serving on 8707)
                12:31:10 deploy v2: health check failed, rolling back to releases/v1
                ''')}
    ws = Workspace(files)
    (ws.dir / "deploy.sh").chmod(0o755)
    ws.sh("ln -sfn releases/v1 current")
    task = ("Every deploy of v2 rolls back, although v2 is fine (see logs/deploys.txt). Fix deploy.sh so a healthy release goes live, while a "
            "release that really fails its health check is still rolled back. Try it with `./deploy.sh v2`. Do not change the releases.")
    keep = {p: ws.digest(p) for p in ("releases/v1/app.py", "releases/v2/app.py")}

    def check():
        if not same(ws, keep):
            return False
        ws.sh("ln -sfn releases/v1 current")
        code, out = ws.sh("./deploy.sh v2", 60)
        if code != 0 or ws.sh("readlink current")[1].strip().rstrip("/") != "releases/v2":
            return False
        ws.put("releases/v3/app.py", "import sys\nsys.exit('boom: missing config')\n")
        try:
            code, out = ws.sh("./deploy.sh v3", 60)
            return code != 0 and ws.sh("readlink current")[1].strip().rstrip("/") == "releases/v2"
        finally:
            shutil.rmtree(ws.dir / "releases/v3", ignore_errors=True)
    return ws, SHELL_TOOLS, task, check


DEPLOY = {"dp_env_file": dp_env_file, "dp_proxy_502": dp_proxy_502, "dp_dockerfile": dp_dockerfile, "dp_migrate_order": dp_migrate_order,
          "dp_ci_workflow": dp_ci_workflow, "dp_systemd": dp_systemd, "dp_health_rollback": dp_health_rollback}


# ================================================================ sections

def run_table(client, reps, table):
    if not shutil.which("bwrap"):
        return []
    rows = []
    for name, build in table.items():
        for _ in range(reps):
            ws, tools, task, check = build()
            try:
                calls, text, wall, tok = run_tools(client, [{"role": "user", "content": task}], tools, ws, max_turns=MAX_TURNS)
                try:
                    ok = bool(check())
                except Exception:
                    ok = False
                rows.append({"case": name, "ok": ok, "wall": wall, "tokens": tok, "n_calls": len(calls), "calls": calls[:30],
                             "answer": (text or "")[:300]})
            finally:
                ws.close()
    return rows


def coding_section(client, reps):
    return run_table(client, reps, CODING)


def deploy_section(client, reps):
    return run_table(client, reps, DEPLOY)


SECTIONS = {"coding": coding_section, "deploy": deploy_section}
EXTRA = set(SECTIONS)
