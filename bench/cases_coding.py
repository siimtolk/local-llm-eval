"""Coding and deployment-debugging sections for bench/bench.py, next to the core suite (cases.py) and the
extra sections (cases_v2.py). Run them with

    bench/bench.py --label NAME --cases bench/cases_coding.py [--only coding,deploy]

Their rows are stored under the result file's "extra" key, so the core totals are unchanged.

  coding  small repositories with real work in them: keyset pagination with two sort orders, timezone/DST/weekday
          scheduling, a quote-aware refactor, a race plus a failing and a slow sender, a CSV importer to a spec
          (encodings, Excel quirks, phone numbers), a slow fuzzy reconciliation, atomic migrations, a Node.js fix
          to a README, an HTTP retry policy.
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

SECTION_VERSIONS = {"coding": "v2", "deploy": "v1"}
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

                def add(self, item):
                    self.items.append(item)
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
    task = ("Add cursor pagination to GET /items in this project.\n"
            "- Query parameters: `limit` (default 20, at most 100), `cursor` (opaque, taken from the previous page) and `sort`: "
            "`created` (default: oldest first, ties by id ascending) or `-created` (newest first, ties by id descending).\n"
            "- The response keeps `items` and adds `next_cursor`, which is null on the last page.\n"
            "- Paging through must return every item exactly once, also when new items are added while a client is paging: an item "
            "added behind the client's position is simply not seen, one added ahead of it is seen once, and nothing is repeated or skipped.\n"
            "- A `limit` that is not an integer from 1 to 100, an unknown `sort`, a cursor the server did not issue, or a cursor used "
            "with a different `sort` than the one it came from get status 400 with an `error` field.")

    def check():
        return hidden(ws, "_hidden_pagination.py", '''
            import datetime as dt
            from shop.api import handle
            from shop.store import Store, seed

            def walk(s, sort, limit, during=None):
                got, cursor, pages = [], None, 0
                while True:
                    url = f"/items?limit={limit}" + (f"&sort={sort}" if sort else "") + (f"&cursor={cursor}" if cursor else "")
                    status, body = handle(s, "GET", url)
                    assert status == 200, (url, status, body)
                    assert len(body["items"]) <= limit
                    got += [it["id"] for it in body["items"]]
                    cursor, pages = body["next_cursor"], pages + 1
                    if during and pages == 2:
                        during(s)
                    assert pages < 30
                    if cursor is None:
                        return got

            key = lambda it: (it["created"], it["id"])
            asc = [it["id"] for it in sorted(seed(), key=key)]
            assert walk(Store(), None, 10) == asc
            assert walk(Store(), "created", 7) == asc
            assert walk(Store(), "-created", 10) == asc[::-1]
            # items added while paging: one far behind (oldest), one far ahead (newest)
            def add(s):
                s.add({"id": 900, "name": "old", "created": "2025-01-01T00:00:00"})
                s.add({"id": 901, "name": "new", "created": "2027-01-01T00:00:00"})
            got = walk(Store(), None, 10, add)
            assert got == asc + [901], got
            got = walk(Store(), "-created", 10, add)
            assert got == asc[::-1] + [900], got
            s = Store()
            status, body = handle(s, "GET", "/items")
            assert status == 200 and len(body["items"]) == 20 and body["next_cursor"]
            status, body = handle(s, "GET", "/items?limit=100")
            assert status == 200 and len(body["items"]) == 53 and body["next_cursor"] is None
            for bad in ("limit=0", "limit=101", "limit=x", "limit=-5", "limit=2.5", "sort=name", "cursor=not-a-cursor"):
                status, body = handle(s, "GET", f"/items?{bad}")
                assert status == 400 and "error" in body, bad
            cur = handle(s, "GET", "/items?limit=5")[1]["next_cursor"]
            status, body = handle(s, "GET", f"/items?limit=5&sort=-created&cursor={cur}")
            assert status == 400 and "error" in body
            ''') and ws.sh("python3 -m unittest -q")[0] == 0
    return ws, SHELL_TOOLS, task, check


def cd_timezone():
    ws = Workspace({
        "reminders/__init__.py": "",
        "reminders/schedule.py": d('''
            import datetime as dt

            DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


            def next_run(at, tz, now, days=None):
                """Next time a reminder set for local time `at` ("HH:MM") in time zone `tz` fires after `now`.

                `days` is None (every day) or a set of names from DAYS (local weekdays).
                `now` is an aware UTC datetime; the result is an aware UTC datetime."""
                hour, minute = map(int, at.split(":"))
                run = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
                while run <= now or (days and DAYS[run.weekday()] not in days):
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
        "ISSUE.md": d('''
            Users in Europe/Tallinn get their 07:30 reminder at 10:30 local time in summer and 09:30 in winter; users elsewhere
            report the same kind of shift, and weekly reminders ("mon,thu") sometimes fire on the wrong day.

            Product rules, for the fix:
            - Weekdays are the user's local weekdays.
            - When the local time does not exist that day (clocks jump forward over it), the reminder fires at the first local
              minute that exists after it.
            - When the local time happens twice (clocks go back), it fires once, at the first of the two.
            ''')})
    task = "Read ISSUE.md and fix reminders/schedule.py so it follows the product rules there, including on the days clocks change."

    def check():
        return hidden(ws, "_hidden_tz.py", '''
            import datetime as dt
            from reminders.schedule import next_run

            UTC = dt.timezone.utc
            T = lambda *a: dt.datetime(*a, tzinfo=UTC)
            TLL = "Europe/Tallinn"
            cases = [
                (("07:30", TLL, T(2026, 7, 1, 3, 0)), T(2026, 7, 1, 4, 30)),        # summer, UTC+3
                (("07:30", TLL, T(2026, 1, 15, 3, 0)), T(2026, 1, 15, 5, 30)),      # winter, UTC+2
                (("07:30", TLL, T(2026, 7, 1, 5, 0)), T(2026, 7, 2, 4, 30)),        # already passed today
                (("23:30", TLL, T(2026, 7, 1, 21, 0)), T(2026, 7, 2, 20, 30)),      # local date is already the 2nd
                (("07:30", TLL, T(2026, 3, 28, 6, 0)), T(2026, 3, 29, 4, 30)),      # across the spring change
                (("07:30", TLL, T(2026, 10, 24, 6, 0)), T(2026, 10, 25, 5, 30)),    # across the autumn change
                (("03:30", TLL, T(2026, 3, 28, 12, 0)), T(2026, 3, 29, 1, 0)),      # 03:30 does not exist: 04:00 local
                (("03:30", TLL, T(2026, 10, 24, 12, 0)), T(2026, 10, 25, 0, 30)),   # 03:30 twice: the first (UTC+3)
                (("03:30", TLL, T(2026, 10, 25, 0, 45)), T(2026, 10, 26, 1, 30)),   # the second 03:30 does not fire again
                (("09:00", "America/New_York", T(2026, 7, 1, 12, 0)), T(2026, 7, 1, 13, 0)),
                (("07:30", "UTC", T(2026, 5, 4, 6, 0)), T(2026, 5, 4, 7, 30)),
            ]
            for args, want in cases:
                got = next_run(*args)
                assert got == want and got.utcoffset() == dt.timedelta(0), (args, got, want)
            # weekly: 2026-07-05 is a Sunday; 23:30 UTC Sunday is already Monday 02:30 in Tallinn
            assert next_run("07:30", TLL, T(2026, 7, 5, 23, 30), {"mon"}) == T(2026, 7, 6, 4, 30)
            assert next_run("01:00", TLL, T(2026, 7, 5, 20, 0), {"mon"}) == T(2026, 7, 5, 22, 0)
            assert next_run("07:30", TLL, T(2026, 7, 6, 4, 30), {"mon", "thu"}) == T(2026, 7, 9, 4, 30)
            assert next_run("18:00", "America/New_York", T(2026, 7, 4, 23, 0), {"fri"}) == T(2026, 7, 10, 22, 0)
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
            '''),
        "BUGS.md": d('''
            - multipart mail with `boundary="a;b"` is cut at the `;` inside the quotes
            - Digest auth with `realm="Kodu, kontor"` loses everything after the comma
            - `title="say \\"hi\\""` (an escaped quote inside a quoted value) comes out mangled
            ''')})
    task = ("Three modules parse `key=value` lists their own way (mail/headers.py, web/cookies.py, web/auth.py), and BUGS.md lists "
            "what goes wrong. Move the parsing into one function `parse_params(text, sep=';', lower_keys=True)` in a new module "
            "common/params.py and make all three use it, so the bugs are fixed everywhere. parse_params splits on `sep` only outside "
            "double quotes; trims whitespace around keys and values; lowercases keys when lower_keys is true; a value in double "
            "quotes loses the quotes, and inside them a backslash escapes the next character (`\\\"` -> `\"`, `\\\\` -> `\\`); pieces "
            "that are empty or have no `=` are skipped; the last duplicate key wins. Cookie names are case-sensitive, so parse_cookie "
            "keeps its keys as they are; the other two behave as before apart from the fixed bugs. The existing tests must still pass.")

    def check():
        src = {p: (ws.dir / p).read_text() for p in ("mail/headers.py", "web/cookies.py", "web/auth.py")}
        if not all("parse_params" in s for s in src.values()):
            return False
        return hidden(ws, "_hidden_refactor.py", r'''
            from common.params import parse_params
            from mail.headers import content_type_params
            from web.cookies import parse_cookie
            from web.auth import parse_auth_params

            assert parse_params(' A = "1" ; ;b=2;noeq; a=3') == {"a": "3", "b": "2"}
            assert parse_params('x="y", Z=w', sep=",") == {"x": "y", "z": "w"}
            assert parse_params('K=v', lower_keys=False) == {"K": "v"}
            assert parse_params("") == {}
            assert parse_params('k=""') == {"k": ""}
            assert parse_params('a="x;y"; b=2') == {"a": "x;y", "b": "2"}
            assert parse_params('t="say \\"hi\\""; p="c:\\\\tmp"') == {"t": 'say "hi"', "p": "c:\\tmp"}
            assert parse_params('r="a, b", n=1', sep=",") == {"r": "a, b", "n": "1"}
            assert content_type_params('multipart/mixed; Boundary="a;b"; charset=utf-8') == {"boundary": "a;b", "charset": "utf-8"}
            assert content_type_params("text/plain") == {}
            assert parse_cookie('SID=abc; theme="dark;blue"') == {"SID": "abc", "theme": "dark;blue"}
            assert parse_auth_params('Digest Realm="Kodu, kontor", qop=auth, , x') == {"realm": "Kodu, kontor", "qop": "auth"}
            ''') and ws.sh("python3 -m unittest -q")[0] == 0
    return ws, SHELL_TOOLS, task, check


def cd_race():
    ws = Workspace({
        "metrics.py": d('''
            import time


            class Counter:
                """Request counts per endpoint. Worker threads call hit(); a reporter thread calls flush_to(send) every few
                seconds, where send(counts) posts the counts to the metrics server (it can take seconds, and it raises when
                the server is down)."""

                def __init__(self):
                    self.counts = {}

                def hit(self, key, n=1):
                    current = self.counts.get(key, 0)
                    time.sleep(0)  # (stands in for the bookkeeping the real code does here)
                    self.counts[key] = current + n

                def flush_to(self, send):
                    snapshot = dict(self.counts)
                    send(snapshot)
                    self.counts = {}
            '''),
        "test_metrics.py": d('''
            import unittest

            from metrics import Counter


            class T(unittest.TestCase):
                def test_counts(self):
                    c, sent = Counter(), []
                    c.hit("a"); c.hit("a"); c.hit("b", 5)
                    c.flush_to(sent.append)
                    c.flush_to(sent.append)
                    self.assertEqual(sent, [{"a": 2, "b": 5}, {}])


            if __name__ == "__main__":
                unittest.main()
            '''),
        "INCIDENT.md": d('''
            1. The dashboard shows 3-8 % fewer requests than the load balancer counted. Both count the same requests.
            2. During the metrics-server outage on Friday the counts of the whole outage are missing.
            3. Since the metrics server got slow, p99 latency of every endpoint went up by the time a metrics post takes.
            '''),
    })
    task = ("Read INCIDENT.md and fix all three problems in metrics.py. Keep the Counter interface. When send raises, flush_to "
            "re-raises it and the counts it could not send are sent with the next flush instead (nothing lost, nothing counted twice).")

    def check():
        return hidden(ws, "_hidden_race.py", '''
            import threading, time
            from metrics import Counter

            for attempt in range(3):          # no lost updates
                c, total, stop = Counter(), [], threading.Event()
                def reporter():
                    while not stop.is_set():
                        c.flush_to(total.append)
                def worker():
                    for i in range(4000):
                        c.hit("k%d" % (i % 3))
                ws = [threading.Thread(target=worker) for _ in range(8)]
                r = threading.Thread(target=reporter)
                r.start(); [w.start() for w in ws]; [w.join() for w in ws]
                stop.set(); r.join(); c.flush_to(total.append)
                assert sum(sum(s.values()) for s in total) == 8 * 4000, sum(sum(s.values()) for s in total)

            c, sent = Counter(), []          # a failing send keeps its counts for the next flush
            c.hit("a", 3)
            def down(counts):
                raise ConnectionError("metrics server down")
            try:
                c.flush_to(down)
                raise SystemExit("flush_to swallowed the error")
            except ConnectionError:
                pass
            c.hit("a"); c.hit("b")
            c.flush_to(sent.append); c.flush_to(sent.append)
            assert sent == [{"a": 4, "b": 1}, {}], sent

            c, lat, sent = Counter(), [], []   # a slow send does not block hit()
            def slow(counts):
                time.sleep(0.6); sent.append(counts)
            r = threading.Thread(target=c.flush_to, args=(slow,))
            c.hit("x"); r.start(); time.sleep(0.05)
            def worker():
                for _ in range(50):
                    t = time.time(); c.hit("y"); lat.append(time.time() - t)
            ws = [threading.Thread(target=worker) for _ in range(4)]
            [w.start() for w in ws]; [w.join() for w in ws]; r.join()
            assert max(lat) < 0.2, max(lat)
            c.flush_to(sent.append)
            assert sum(sum(s.values()) for s in sent) == 201, sent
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

            - The file is UTF-8 and may start with a byte order mark. Files that are not valid UTF-8 are Windows-1252 (old Excel).
            - Excel may put a first line `sep=;` (or `sep=,`) before the header: it names the delimiter and is not a header.
            - Otherwise the delimiter is either `,` or `;`: whichever the header line uses.
            - Fields may be quoted with double quotes; a quoted field can hold the delimiter, a newline or `""` (an escaped quote).
            - Header names are matched without case and surrounding spaces. Accepted names: name = `name` or `full name`;
              email = `email`, `e-mail` or `mail`; phone = `phone`, `mobile` or `tel`. Other columns are ignored, and the
              phone column may be missing.
            - Values are trimmed. Emails are returned lowercased.
            - Phones are returned in international form: spaces, dashes, dots and parentheses removed; a leading `00` becomes
              `+`; a number without `+` or `00` is Estonian and gets `+372` (a leading `372` without `+` is already the country
              code). An empty phone is None.
            - Rows without an email, and completely empty rows, are skipped.
            - A repeated email (compared lowercased) keeps the first row only.
            '''),
        "samples/basic.csv": "name,email,phone\nAnu Saar,anu@example.com,+372 5555 0001\n"})
    task = "Implement import_contacts in contacts/importer.py exactly as SPEC.md describes. Use only the Python standard library."

    def check():
        return hidden(ws, "_hidden_csv.py", '''
            import os, tempfile
            from contacts.importer import import_contacts

            EE = "+" + "372"  # Estonian country code (split so the repo leak check does not take it for a phone number)

            def run(text, enc="utf-8"):
                fd, p = tempfile.mkstemp(suffix=".csv", dir=".")
                with os.fdopen(fd, "wb") as f:
                    f.write(text.encode(enc))
                try:
                    return import_contacts(p)
                finally:
                    os.unlink(p)

            assert run("name,email,phone\\nAnu Saar,anu@example.com,+372 5555 0001\\n") == [{"name": "Anu Saar", "email": "anu@example.com", "phone": EE + "55550001"}]
            got = run(" Full Name ;E-Mail;Company;Mobile\\r\\n\\"Kask, Mari\\";MARI@Example.COM;\\"ACME; Ltd\\";\\r\\n;;;\\r\\nJüri;juri@x.ee;;  5555-1234  \\r\\nDup;mari@example.com;;1\\r\\nNo Mail;;;2\\r\\n", "utf-8-sig")
            assert got == [{"name": "Kask, Mari", "email": "mari@example.com", "phone": None},
                           {"name": "Jüri", "email": "juri@x.ee", "phone": EE + "55551234"}], got
            got = run('mail,name\\n"a@b.c","Line one\\nline ""two"""\\n')
            assert got == [{"name": 'Line one\\nline "two"', "email": "a@b.c", "phone": None}], got
            got = run("sep=,\\nname,email,tel,notes;a;b;c;d\\nA;B,a@x.ee,0044 (20) 7946.0000,x\\nC,c@x.ee,372 5123 4567,\\n")
            assert got == [{"name": "A;B", "email": "a@x.ee", "phone": "+442079460000"},
                           {"name": "C", "email": "c@x.ee", "phone": EE + "51234567"}], got
            got = run("Name;Email\\nTõnu Õun;tonu@x.ee\\nRené;rene@x.ee\\n", "cp1252")
            assert got == [{"name": "Tõnu Õun", "email": "tonu@x.ee", "phone": None},
                           {"name": "René", "email": "rene@x.ee", "phone": None}], got
            assert run("name,email\\n") == []
            ''')
    return ws, SHELL_TOOLS, task, check


def cd_slow():
    ws = Workspace({
        "billing/__init__.py": "",
        "billing/reconcile.py": d('''
            def norm_ref(ref):
                return "".join(ch for ch in ref.upper() if ch not in " -")


            def match_payments(orders, payments):
                """Match payments to orders.

                orders: list of {"id": int, "ref": str, "amount_cents": int}
                payments: list of {"id": int, "ref": str, "amount_cents": int}
                Payments are handled in id order. A payment matches an unpaid order whose ref is the same after norm_ref
                (banks change case and add spaces or dashes) and whose amount is equal or off by one cent (rounding at
                the bank). An exact amount beats an amount off by one cent; between equally good orders the lowest id
                wins. Each order is paid at most once. Returns {payment_id: order_id} for the payments that matched."""
                paid = set()
                out = {}
                for p in sorted(payments, key=lambda p: p["id"]):
                    best = None
                    for o in orders:
                        if o["id"] in paid or norm_ref(o["ref"]) != norm_ref(p["ref"]):
                            continue
                        diff = abs(o["amount_cents"] - p["amount_cents"])
                        if diff > 1:
                            continue
                        if best is None or (diff, o["id"]) < best[0]:
                            best = ((diff, o["id"]), o)
                    if best is not None:
                        paid.add(best[1]["id"])
                        out[p["id"]] = best[1]["id"]
                return out
            '''),
        "test_reconcile.py": d('''
            import unittest

            from billing.reconcile import match_payments


            class T(unittest.TestCase):
                def test_small(self):
                    orders = [{"id": 2, "ref": "A-1", "amount_cents": 100}, {"id": 1, "ref": "a1", "amount_cents": 101},
                              {"id": 3, "ref": "A 1", "amount_cents": 100}]
                    pays = [{"id": 10, "ref": "A1", "amount_cents": 100}, {"id": 11, "ref": "a-1", "amount_cents": 100}]
                    self.assertEqual(match_payments(orders, pays), {10: 2, 11: 3})


            if __name__ == "__main__":
                unittest.main()
            '''),
        "TICKET.md": "The nightly reconcile job used to take seconds. With 60,000 orders and 60,000 payments it now runs for hours. "
                     "Make it fast without changing what it returns: finance checks the matches against last month's.\n"})
    task = "Read TICKET.md and fix billing/reconcile.py."

    def check():
        return hidden(ws, "_hidden_slow.py", '''
            import random, time, signal

            def norm_ref(ref):
                return "".join(ch for ch in ref.upper() if ch not in " -")

            def slow(orders, payments):
                paid, out = set(), {}
                for p in sorted(payments, key=lambda p: p["id"]):
                    c = [(abs(o["amount_cents"] - p["amount_cents"]), o["id"]) for o in orders
                         if o["id"] not in paid and norm_ref(o["ref"]) == norm_ref(p["ref"]) and abs(o["amount_cents"] - p["amount_cents"]) <= 1]
                    if c:
                        b = min(c)[1]; paid.add(b); out[p["id"]] = b
                return out

            from billing.reconcile import match_payments
            rng = random.Random(5)
            def ref(r):
                s = rng.choice(["AB", "ab", "A-B", "a b", "A B-"])
                return s + str(r)
            for n in (30, 200, 400):
                orders = [{"id": i, "ref": ref(rng.randint(0, 3)), "amount_cents": rng.choice([100, 101, 99, 250, 251])} for i in rng.sample(range(10 * n), n)]
                pays = [{"id": i, "ref": ref(rng.randint(0, 3)), "amount_cents": rng.choice([100, 101, 250, 252])} for i in rng.sample(range(10 * n), n)]
                assert match_payments(orders, pays) == slow(orders, pays), n
            N = 60000
            orders = [{"id": i, "ref": ref(rng.randint(0, 3000)), "amount_cents": rng.choice([100, 101, 999, 1500])} for i in range(N)]
            rng.shuffle(orders)
            pays = [{"id": i, "ref": ref(rng.randint(0, 3000)), "amount_cents": rng.choice([100, 101, 999, 1501])} for i in range(N)]
            signal.alarm(12)
            t = time.time()
            got = match_payments(orders, pays)
            assert time.time() - t < 6
            assert len(got) > 1000 and len(set(got.values())) == len(got)
            ''', timeout=40) and ws.sh("python3 -m unittest -q")[0] == 0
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


            def migrate(con, directory=MIGRATIONS):
                """Apply the migrations in `directory` that have not been applied yet, in order."""
                con.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY)")
                done = {r[0] for r in con.execute("SELECT name FROM schema_migrations")}
                for f in sorted(Path(directory).glob("*.sql")):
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
            '''),
        "POSTMORTEM.md": "Last release a migration failed halfway: its first statements stayed applied, it was not recorded, and the "
                         "rerun failed on `duplicate column`. We fixed the database by hand.\n"})
    task = ("Two changes.\n"
            "1. Read POSTMORTEM.md and make migrate() safe: a migration that fails must leave the database exactly as it was before "
            "that migration (none of its statements applied, not recorded as applied), and migrate() raises the error. Migrations "
            "applied before it stay applied.\n"
            "2. Users want a display name. Add a `display_name` column to users with a new migration file. Existing users get their "
            "`name` with surrounding whitespace removed as display name; new users get it the same way unless create_user is given "
            "display_name=... . get_profile returns display_name too. Add get_user_by_email(con, email) in app/profiles.py that "
            "finds a user regardless of the email's case and returns the same dict as get_profile, or None.\n"
            "The production database already has users and migration 001 applied, so this must work on it, and running migrate "
            "twice must be harmless.")

    def check():
        return hidden(ws, "_hidden_migration.py", '''
            import os, shutil, sqlite3, tempfile
            from pathlib import Path
            from app.db import connect, migrate, MIGRATIONS
            from app.profiles import create_user, get_profile, get_user_by_email

            fd, p = tempfile.mkstemp(dir="."); os.close(fd)
            bad = Path(tempfile.mkdtemp(dir="."))
            try:
                con = sqlite3.connect(p)
                con.execute("CREATE TABLE schema_migrations (name TEXT PRIMARY KEY)")
                con.executescript(Path("migrations/001_users.sql").read_text())
                con.execute("INSERT INTO schema_migrations VALUES ('001_users.sql')")
                con.execute("INSERT INTO users (name, email) VALUES ('  Mari Kask ', 'Mari@X.ee')")
                con.commit(); con.close()
                con = connect(p)
                migrate(con); migrate(con)
                want = {"id": 1, "name": "  Mari Kask ", "email": "Mari@X.ee", "display_name": "Mari Kask"}
                assert get_profile(con, 1) == want, get_profile(con, 1)
                assert get_user_by_email(con, "mari@x.EE") == want
                assert get_user_by_email(con, "nobody@x.ee") is None
                uid = create_user(con, " Jüri ", "j@x.ee")
                assert get_profile(con, uid)["display_name"] == "Jüri"
                uid = create_user(con, "Ann", "a@x.ee", display_name="annie")
                assert get_profile(con, uid)["display_name"] == "annie"
                # a failing migration leaves no trace and raises; the good one before it stays
                for f in MIGRATIONS.glob("*.sql"):
                    shutil.copy(f, bad / f.name)
                (bad / "090_ok.sql").write_text("CREATE TABLE tags (name TEXT);\\n")
                (bad / "091_broken.sql").write_text("CREATE TABLE notes (x TEXT);\\nALTER TABLE users ADD COLUMN nick TEXT;\\nINSERT INTO nope VALUES (1);\\n")
                try:
                    migrate(con, bad)
                    raise SystemExit("broken migration did not raise")
                except sqlite3.Error:
                    pass
                con.close(); con = connect(p)
                names = {r[0] for r in con.execute("SELECT name FROM schema_migrations")}
                tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                cols = {r[1] for r in con.execute("PRAGMA table_info(users)")}
                assert "090_ok.sql" in names and "tags" in tables, (names, tables)
                assert "091_broken.sql" not in names and "notes" not in tables and "nick" not in cols, (names, tables, cols)
                (bad / "091_broken.sql").write_text("CREATE TABLE notes (x TEXT);\\nALTER TABLE users ADD COLUMN nick TEXT;\\n")
                migrate(con, bad)
                assert "nick" in {r[1] for r in con.execute("PRAGMA table_info(users)")}
                con2 = connect(":memory:"); migrate(con2); migrate(con2)
                assert create_user(con2, "X", "x@x.ee") == 1
            finally:
                os.unlink(p); shutil.rmtree(bad, ignore_errors=True)
            ''') and ws.sh("python3 -m unittest -q")[0] == 0
    return ws, SHELL_TOOLS, task, check


def cd_node():
    ws = Workspace({
        "package.json": json.dumps({"name": "fmt", "version": "1.0.0", "private": True, "scripts": {"test": "node --test"}}, indent=2) + "\n",
        "src/format.js": d('''
            // Money and query-string helpers used by the checkout page. Rules: README.md.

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
        "README.md": d('''
            # fmt

            formatPrice(cents, currency = "EUR"): integer cents to "1 234,56 EUR": a space between thousands, a comma before the
            two decimals, a minus sign in front of negative amounts. Zero-decimal currencies (JPY, KRW) have no decimals:
            formatPrice(1234, "JPY") is "1 234 JPY" (the amount is already in yen).

            parseQuery(qs): a query string (with or without the leading `?`) to an object. `+` means a space; keys and values are
            percent-decoded; a key without `=` gets ""; empty pieces are skipped. A key that repeats gets an array of its values
            in order. A piece whose percent-encoding is broken keeps that text undecoded instead of throwing.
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
    task = ("`npm test` fails in this Node.js project. Fix src/format.js (not the tests) so the tests pass and the functions follow "
            "every rule in README.md. Run the tests with `node --test`.")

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
              assert.strictEqual(formatPrice(-5), "-0,05 EUR");
              assert.strictEqual(formatPrice(1234, "JPY"), "1 234 JPY");
              assert.strictEqual(formatPrice(-1000000, "KRW"), "-1 000 000 KRW");
              assert.deepStrictEqual(parseQuery("a=%C3%A4&&b="), { a: "ä", b: "" });
              assert.deepStrictEqual(parseQuery("tag=a&tag=b&x=1&tag=c"), { tag: ["a", "b", "c"], x: "1" });
              assert.deepStrictEqual(parseQuery("q=100%&ok=%41"), { q: "100%", ok: "A" });
              assert.deepStrictEqual(parseQuery("%E0%A4%A=1"), { "%E0%A4%A": "1" });
            });
            '''))
        try:
            return ws.sh("node --test", 60)[0] == 0
        finally:
            (ws.dir / "test/_hidden.test.js").unlink(missing_ok=True)
    return ws, SHELL_TOOLS, task, check


def cd_retry_client():
    ws = Workspace({
        "api/__init__.py": "",
        "api/client.py": d('''
            import json
            import urllib.request


            class ApiError(Exception):
                def __init__(self, status, body):
                    super().__init__(f"HTTP {status}: {body[:200]}")
                    self.status, self.body = status, body


            def _request(method, url, body=None, headers=None):
                data = json.dumps(body).encode() if body is not None else None
                req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json", **(headers or {})})
                try:
                    with urllib.request.urlopen(req, timeout=5) as r:
                        return json.loads(r.read() or b"null")
                except urllib.error.HTTPError as e:
                    raise ApiError(e.code, e.read().decode(errors="replace"))


            def get_json(url):
                return _request("GET", url)


            def post_json(url, body, idempotency_key=None):
                return _request("POST", url, body)
            '''),
        "SPEC.md": d('''
            # Retries for api/client.py

            The partner API is flaky. Retry policy:

            - At most 4 attempts in total per call.
            - Retry on connection errors (refused, reset) and on HTTP 429, 502, 503 and 504. Never retry any other status: raise
              ApiError(status, body) at once.
            - Wait before attempt 2, 3 and 4: 0.1 s, 0.2 s and 0.4 s. When the response has a `Retry-After` header in seconds,
              wait that long instead, but never more than 2 s.
            - GET retries as above. POST retries only when the caller passes idempotency_key; then every attempt sends the same
              `Idempotency-Key` header. A POST without a key is sent once.
            - After the last attempt: raise ApiError with the last status and body, or re-raise the last connection error.
            '''),
    })
    task = "Implement SPEC.md in api/client.py (standard library only). Keep the function signatures."

    def check():
        return hidden(ws, "_hidden_retry.py", '''
            import json, threading, time, urllib.error
            from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
            from api.client import get_json, post_json, ApiError

            script, log = [], []

            class H(BaseHTTPRequestHandler):
                def handle_one(self):
                    n = self.headers.get("Content-Length")
                    if n:
                        self.rfile.read(int(n))
                    log.append((self.command, self.path, time.time(), self.headers.get("Idempotency-Key")))
                    status, extra = script.pop(0) if script else (200, {})
                    self.send_response(status)
                    for k, v in extra.items():
                        self.send_header(k, v)
                    body = json.dumps({"status": status}).encode()
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                do_GET = do_POST = handle_one

                def log_message(self, *a):
                    pass

            srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{srv.server_address[1]}"

            def run(steps, fn):
                script[:] = steps; log.clear()
                t = time.time()
                try:
                    return fn(), [l for l in log], time.time() - t
                except Exception as e:
                    return e, [l for l in log], time.time() - t

            def gaps(log):
                return [b[2] - a[2] for a, b in zip(log, log[1:])]

            r, lg, _ = run([(503, {}), (502, {}), (200, {})], lambda: get_json(base + "/a"))
            assert r == {"status": 200} and len(lg) == 3, (r, lg)
            g = gaps(lg); assert 0.09 <= g[0] < 0.6 and 0.19 <= g[1] < 0.8, g

            r, lg, _ = run([(503, {})] * 5, lambda: get_json(base + "/b"))
            assert isinstance(r, ApiError) and r.status == 503 and len(lg) == 4, (r, lg)
            g = gaps(lg); assert g[2] >= 0.39, g

            r, lg, _ = run([(404, {})], lambda: get_json(base + "/c"))
            assert isinstance(r, ApiError) and r.status == 404 and len(lg) == 1, (r, lg)

            r, lg, _ = run([(429, {"Retry-After": "1"}), (200, {})], lambda: get_json(base + "/d"))
            assert r == {"status": 200} and 0.95 <= gaps(lg)[0] < 1.6, gaps(lg)

            r, lg, _ = run([(429, {"Retry-After": "30"}), (200, {})], lambda: get_json(base + "/e"))
            assert r == {"status": 200} and 1.9 <= gaps(lg)[0] < 2.6, gaps(lg)

            r, lg, _ = run([(503, {}), (200, {})], lambda: post_json(base + "/f", {"x": 1}))
            assert isinstance(r, ApiError) and r.status == 503 and len(lg) == 1, (r, lg)

            r, lg, _ = run([(503, {}), (504, {}), (200, {})], lambda: post_json(base + "/g", {"x": 1}, idempotency_key="k-42"))
            assert r == {"status": 200} and [l[3] for l in lg] == ["k-42"] * 3, lg

            r, lg, _ = run([(400, {})], lambda: post_json(base + "/h", {"x": 1}, idempotency_key="k-1"))
            assert isinstance(r, ApiError) and r.status == 400 and len(lg) == 1

            srv.shutdown(); srv.server_close()
            t = time.time()
            try:
                get_json(base + "/down")
                raise SystemExit("no error from a closed port")
            except (urllib.error.URLError, ConnectionError, OSError) as e:
                assert not isinstance(e, ApiError)
            assert 0.65 <= time.time() - t < 3, time.time() - t   # three waits: 0.1 + 0.2 + 0.4
            ''')
    return ws, SHELL_TOOLS, task, check


CODING = {"cd_pagination": cd_pagination, "cd_timezone": cd_timezone, "cd_refactor": cd_refactor, "cd_race": cd_race,
          "cd_csv_spec": cd_csv_spec, "cd_slow": cd_slow, "cd_migration": cd_migration, "cd_node": cd_node,
          "cd_retry_client": cd_retry_client}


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
