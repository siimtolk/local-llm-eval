"""Graders of bench/cases_coding.py: each case's untouched project must fail its check, and a reference fix
must pass it (so a case is neither free nor impossible). Needs bwrap and node; skipped without bwrap."""
import shutil
import sys
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bench"))
import cases_coding as cc  # noqa: E402


def d(s):
    return textwrap.dedent(s).lstrip("\n")


def edit(ws, path, old, new):
    text = (ws.dir / path).read_text()
    assert text.count(old) == 1, (path, old)
    ws.put(path, text.replace(old, new))


SOLUTIONS = {}


def solution(fn):
    SOLUTIONS[fn.__name__.removeprefix("fix_")] = fn
    return fn


@solution
def fix_cd_pagination(ws):
    ws.put("shop/service.py", d('''
        import base64, json


        def list_items(store):
            return sorted(store.all(), key=lambda it: (it["created"], it["id"]))


        def encode(item):
            return base64.urlsafe_b64encode(json.dumps([item["created"], item["id"]]).encode()).decode()


        def page(store, limit, cursor):
            items = list_items(store)
            if cursor is not None:
                try:
                    created, iid = json.loads(base64.urlsafe_b64decode(cursor.encode()))
                except Exception:
                    raise ValueError("bad cursor")
                items = [it for it in items if (it["created"], it["id"]) > (created, iid)]
            chunk = items[:limit]
            return chunk, (encode(chunk[-1]) if len(items) > limit else None)
        '''))
    ws.put("shop/api.py", d('''
        from urllib.parse import urlsplit, parse_qs

        from shop.service import page


        def handle(store, method, url):
            parts = urlsplit(url)
            if method == "GET" and parts.path == "/items":
                q = parse_qs(parts.query)
                raw = q.get("limit", ["20"])[0]
                if not raw.isdigit() or not 1 <= int(raw) <= 100:
                    return 400, {"error": "limit must be 1-100"}
                try:
                    items, nxt = page(store, int(raw), q.get("cursor", [None])[0])
                except ValueError:
                    return 400, {"error": "bad cursor"}
                return 200, {"items": items, "next_cursor": nxt}
            return 404, {"error": "not found"}
        '''))


@solution
def fix_cd_timezone(ws):
    ws.put("reminders/schedule.py", d('''
        import datetime as dt
        from zoneinfo import ZoneInfo


        def next_run(at, tz, now):
            hour, minute = map(int, at.split(":"))
            zone = ZoneInfo(tz)
            local = now.astimezone(zone)
            day = local.date()
            while True:
                run = dt.datetime.combine(day, dt.time(hour, minute), tzinfo=zone).astimezone(dt.timezone.utc)
                if run > now:
                    return run
                day += dt.timedelta(days=1)
        '''))


@solution
def fix_cd_refactor(ws):
    ws.put("common/__init__.py", "")
    ws.put("common/params.py", d('''
        def parse_params(text, sep=";"):
            out = {}
            for piece in text.split(sep):
                k, eq, v = piece.partition("=")
                if not eq or not k.strip():
                    continue
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] == '"':
                    v = v[1:-1]
                out[k.strip().lower()] = v
            return out


        def parse_params_raw_keys(text, sep=";"):
            out = {}
            for piece in text.split(sep):
                k, eq, v = piece.partition("=")
                if eq and k.strip():
                    out[k.strip()] = parse_params("x=" + v)["x"]
            return out
        '''))
    ws.put("mail/headers.py", "from common.params import parse_params\n\n\ndef content_type_params(value):\n    _, _, rest = value.partition(';')\n    return parse_params(rest)\n")
    ws.put("web/cookies.py", "from common.params import parse_params, parse_params_raw_keys\n\n\ndef parse_cookie(value):\n    return parse_params_raw_keys(value)\n")
    ws.put("web/auth.py", "from common.params import parse_params\n\n\ndef parse_auth_params(value):\n    _, _, rest = value.partition(' ')\n    return parse_params(rest, sep=',')\n")


@solution
def fix_cd_race(ws):
    ws.put("metrics.py", d('''
        import threading


        class Counter:
            def __init__(self):
                self.counts = {}
                self.lock = threading.Lock()

            def hit(self, key, n=1):
                with self.lock:
                    self.counts[key] = self.counts.get(key, 0) + n

            def flush(self):
                with self.lock:
                    snapshot, self.counts = self.counts, {}
                return snapshot
        '''))


@solution
def fix_cd_csv_spec(ws):
    ws.put("contacts/importer.py", d('''
        import csv, io

        FIELDS = {"name": ("name", "full name"), "email": ("email", "e-mail", "mail"), "phone": ("phone", "mobile", "tel")}


        def import_contacts(path):
            text = open(path, encoding="utf-8-sig", newline="").read()
            first = text.split("\\n", 1)[0]
            delim = ";" if first.count(";") > first.count(",") else ","
            rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=delim))
            if not rows:
                return []
            head = [h.strip().lower() for h in rows[0]]
            col = {k: next((i for i, h in enumerate(head) if h in names), None) for k, names in FIELDS.items()}
            out, seen = [], set()
            for r in rows[1:]:
                get = lambda k: r[col[k]].strip() if col[k] is not None and col[k] < len(r) else ""
                email = get("email").lower()
                if not email or email in seen:
                    continue
                seen.add(email)
                out.append({"name": get("name"), "email": email, "phone": get("phone") or None})
            return out
        '''))


@solution
def fix_cd_slow(ws):
    ws.put("billing/reconcile.py", d('''
        import heapq
        from collections import defaultdict


        def match_payments(orders, payments):
            open_orders = defaultdict(list)
            for o in orders:
                open_orders[(o["ref"], o["amount_cents"])].append(o["id"])
            for ids in open_orders.values():
                heapq.heapify(ids)
            out = {}
            for p in sorted(payments, key=lambda p: p["id"]):
                ids = open_orders.get((p["ref"], p["amount_cents"]))
                if ids:
                    out[p["id"]] = heapq.heappop(ids)
            return out
        '''))


@solution
def fix_cd_migration(ws):
    ws.put("migrations/002_display_name.sql", "ALTER TABLE users ADD COLUMN display_name TEXT;\nUPDATE users SET display_name = trim(name);\n")
    ws.put("app/profiles.py", d('''
        def get_profile(con, user_id):
            row = con.execute("SELECT id, name, email, display_name FROM users WHERE id = ?", (user_id,)).fetchone()
            return dict(row) if row else None


        def create_user(con, name, email, display_name=None):
            cur = con.execute("INSERT INTO users (name, email, display_name) VALUES (?, ?, ?)",
                              (name, email, display_name if display_name is not None else name.strip()))
            con.commit()
            return cur.lastrowid
        '''))


@solution
def fix_cd_node(ws):
    ws.put("src/format.js", d('''
        function formatPrice(cents, currency = "EUR") {
          const sign = cents < 0 ? "-" : "";
          const abs = Math.abs(cents);
          const whole = String(Math.floor(abs / 100)).replace(/\\B(?=(\\d{3})+(?!\\d))/g, " ");
          return sign + whole + "," + String(abs % 100).padStart(2, "0") + " " + currency;
        }

        function parseQuery(qs) {
          const out = {};
          for (const pair of qs.replace(/^\\?/, "").split("&")) {
            if (!pair) continue;
            const i = pair.indexOf("=");
            const k = i < 0 ? pair : pair.slice(0, i);
            const v = i < 0 ? "" : pair.slice(i + 1);
            out[decodeURIComponent(k.replace(/\\+/g, " "))] = decodeURIComponent(v.replace(/\\+/g, " "));
          }
          return out;
        }

        module.exports = { formatPrice, parseQuery };
        '''))


@solution
def fix_dp_env_file(ws):
    edit(ws, "deploy.sh", "cp deploy/env.example .env", "cp deploy/env.production .env")


@solution
def fix_dp_proxy_502(ws):
    ws.put("proxy.conf", "listen=8703\nupstream=127.0.0.1:8705\n")


@solution
def fix_dp_dockerfile(ws):
    edit(ws, "Dockerfile", "COPY src/ /app/", "COPY src/ .")
    edit(ws, "Dockerfile", "localhost:5000", "localhost:8000")


@solution
def fix_dp_migrate_order(ws):
    edit(ws, "deploy.sh", "set -u\n", "set -u\npython3 migrate.py || exit 1\n")
    edit(ws, "deploy.sh", 'fi\npython3 migrate.py\n', "fi\n")


@solution
def fix_dp_ci_workflow(ws):
    text = (ws.dir / ".github/workflows/ci.yml").read_text()
    text = text.replace("[3.10, 3.11, 3.12]", '["3.10", "3.11", "3.12"]')
    text = text.replace("      - name: Test\n        run: pytest -q\n      - name: Install\n        run: pip install -e .[test]\n",
                        "      - name: Install\n        run: pip install -e .[test]\n      - name: Test\n        run: pytest -q\n")
    ws.put(".github/workflows/ci.yml", text)


@solution
def fix_dp_systemd(ws):
    edit(ws, "deploy/myapp.service", "EnvironmentFile=/etc/myapp/env", "EnvironmentFile=/etc/myapp/app.env")
    edit(ws, "deploy/myapp.service", "ExecStart=venv/bin/python", "ExecStart=/opt/myapp/venv/bin/python")


@solution
def fix_dp_health_rollback(ws):
    edit(ws, "deploy.sh", 'sleep 1\nif curl -sf http://127.0.0.1:8707/health > /dev/null; then\n  echo "release $new is live"; kill $pid; exit 0\nfi\n',
         'for i in $(seq 1 40); do\n  if curl -sf http://127.0.0.1:8707/health > /dev/null; then\n    echo "release $new is live"; kill $pid; exit 0\n  fi\n'
         '  kill -0 $pid 2>/dev/null || break\n  sleep 0.5\ndone\n')


@unittest.skipUnless(shutil.which("bwrap"), "needs bubblewrap")
class Graders(unittest.TestCase):
    def test_every_case_has_a_solution(self):
        self.assertEqual(set(SOLUTIONS), set(cc.CODING) | set(cc.DEPLOY))

    def test_untouched_fails_and_reference_passes(self):
        for name, build in {**cc.CODING, **cc.DEPLOY}.items():
            with self.subTest(case=name):
                ws, tools, task, check = build()
                try:
                    self.assertFalse(check(), "untouched project passes")
                    ws.close()
                    ws, tools, task, check = build()
                    SOLUTIONS[name](ws)
                    self.assertTrue(check(), "reference fix fails")
                finally:
                    ws.close()


if __name__ == "__main__":
    unittest.main()
