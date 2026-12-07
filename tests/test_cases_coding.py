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

        SORTS = {"created": False, "-created": True}


        def list_items(store, sort="created"):
            return sorted(store.all(), key=lambda it: (it["created"], it["id"]), reverse=SORTS[sort])


        def encode(sort, item):
            return base64.urlsafe_b64encode(json.dumps([sort, item["created"], item["id"]]).encode()).decode()


        def page(store, limit, cursor, sort):
            items = list_items(store, sort)
            if cursor is not None:
                try:
                    csort, created, iid = json.loads(base64.urlsafe_b64decode(cursor.encode()))
                except Exception:
                    raise ValueError("bad cursor")
                if csort != sort:
                    raise ValueError("cursor from another sort")
                pos = (created, iid)
                items = [it for it in items if ((it["created"], it["id"]) < pos if SORTS[sort] else (it["created"], it["id"]) > pos)]
            chunk = items[:limit]
            return chunk, (encode(sort, chunk[-1]) if len(items) > limit else None)
        '''))
    ws.put("shop/api.py", d('''
        from urllib.parse import urlsplit, parse_qs

        from shop.service import page, SORTS


        def handle(store, method, url):
            parts = urlsplit(url)
            if method == "GET" and parts.path == "/items":
                q = parse_qs(parts.query)
                raw = q.get("limit", ["20"])[0]
                sort = q.get("sort", ["created"])[0]
                if not raw.isdigit() or not 1 <= int(raw) <= 100:
                    return 400, {"error": "limit must be 1-100"}
                if sort not in SORTS:
                    return 400, {"error": "unknown sort"}
                try:
                    items, nxt = page(store, int(raw), q.get("cursor", [None])[0], sort)
                except ValueError as e:
                    return 400, {"error": str(e)}
                return 200, {"items": items, "next_cursor": nxt}
            return 404, {"error": "not found"}
        '''))


@solution
def fix_cd_timezone(ws):
    ws.put("reminders/schedule.py", d('''
        import datetime as dt
        from zoneinfo import ZoneInfo

        DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
        UTC = dt.timezone.utc


        def _fire_time(day, hour, minute, zone):
            local = dt.datetime.combine(day, dt.time(hour, minute), tzinfo=zone)  # fold=0: the first of two
            for extra in range(0, 181):
                cand = local + dt.timedelta(minutes=extra)
                utc = cand.astimezone(UTC)
                if utc.astimezone(zone).replace(tzinfo=None) == cand.replace(tzinfo=None):
                    return utc
            raise ValueError("no valid local time")


        def next_run(at, tz, now, days=None):
            hour, minute = map(int, at.split(":"))
            zone = ZoneInfo(tz)
            day = now.astimezone(zone).date() - dt.timedelta(days=1)
            for _ in range(15):
                if not days or DAYS[day.weekday()] in days:
                    run = _fire_time(day, hour, minute, zone)
                    if run > now:
                        return run
                day += dt.timedelta(days=1)
            raise ValueError("no run in two weeks")
        '''))


@solution
def fix_cd_refactor(ws):
    ws.put("common/__init__.py", "")
    ws.put("common/params.py", d(r'''
        def _split(text, sep):
            pieces, cur, quoted, esc = [], [], False, False
            for ch in text:
                if esc:
                    cur.append(ch); esc = False
                elif quoted and ch == "\\":
                    cur.append(ch); esc = True
                elif ch == '"':
                    cur.append(ch); quoted = not quoted
                elif ch == sep and not quoted:
                    pieces.append("".join(cur)); cur = []
                else:
                    cur.append(ch)
            pieces.append("".join(cur))
            return pieces


        def _unquote(v):
            if len(v) >= 2 and v[0] == v[-1] == '"':
                out, esc = [], False
                for ch in v[1:-1]:
                    if esc:
                        out.append(ch); esc = False
                    elif ch == "\\":
                        esc = True
                    else:
                        out.append(ch)
                return "".join(out)
            return v


        def parse_params(text, sep=";", lower_keys=True):
            out = {}
            for piece in _split(text, sep):
                k, eq, v = piece.partition("=")
                k = k.strip()
                if not eq or not k:
                    continue
                out[k.lower() if lower_keys else k] = _unquote(v.strip())
            return out
        '''))
    ws.put("mail/headers.py", "from common.params import parse_params\n\n\ndef content_type_params(value):\n    _, _, rest = value.partition(';')\n    return parse_params(rest)\n")
    ws.put("web/cookies.py", "from common.params import parse_params\n\n\ndef parse_cookie(value):\n    return parse_params(value, lower_keys=False)\n")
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

            def flush_to(self, send):
                with self.lock:
                    snapshot, self.counts = self.counts, {}
                try:
                    send(snapshot)
                except BaseException:
                    with self.lock:
                        for k, v in snapshot.items():
                            self.counts[k] = self.counts.get(k, 0) + v
                    raise
        '''))


@solution
def fix_cd_csv_spec(ws):
    ws.put("contacts/importer.py", d('''
        import csv, io, re

        FIELDS = {"name": ("name", "full name"), "email": ("email", "e-mail", "mail"), "phone": ("phone", "mobile", "tel")}


        def phone(raw):
            p = re.sub(r"[\\s\\-.()]", "", raw)
            if not p:
                return None
            if p.startswith("+"):
                return p
            if p.startswith("00"):
                return "+" + p[2:]
            if p.startswith("372"):
                return "+" + p
            return "+372" + p


        def import_contacts(path):
            raw = open(path, "rb").read()
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = raw.decode("cp1252")
            first, _, rest = text.partition("\\n")
            m = re.fullmatch(r"sep=(.)\\r?", first)
            if m:
                delim, text = m.group(1), rest
            else:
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
                out.append({"name": get("name"), "email": email, "phone": phone(get("phone"))})
            return out
        '''))


@solution
def fix_cd_slow(ws):
    ws.put("billing/reconcile.py", d('''
        import heapq
        from collections import defaultdict


        def norm_ref(ref):
            return "".join(ch for ch in ref.upper() if ch not in " -")


        def match_payments(orders, payments):
            open_orders = defaultdict(list)
            for o in orders:
                open_orders[(norm_ref(o["ref"]), o["amount_cents"])].append(o["id"])
            for ids in open_orders.values():
                heapq.heapify(ids)
            out = {}
            for p in sorted(payments, key=lambda p: p["id"]):
                ref, amt = norm_ref(p["ref"]), p["amount_cents"]
                best = None
                for diff, a in ((0, amt), (1, amt - 1), (1, amt + 1)):
                    ids = open_orders.get((ref, a))
                    if ids and (best is None or (diff, ids[0]) < best[0]):
                        best = ((diff, ids[0]), ids)
                if best:
                    out[p["id"]] = heapq.heappop(best[1])
            return out
        '''))


@solution
def fix_cd_migration(ws):
    ws.put("migrations/002_display_name.sql", "ALTER TABLE users ADD COLUMN display_name TEXT;\nUPDATE users SET display_name = trim(name);\n")
    edit(ws, "app/db.py", '''        con.executescript(f.read_text())
        con.execute("INSERT INTO schema_migrations VALUES (?)", (f.name,))
    con.commit()''', '''        name = f.name.replace("'", "''")
        try:
            con.executescript("BEGIN;\\n" + f.read_text() + f"\\n;INSERT INTO schema_migrations VALUES ('{name}');\\nCOMMIT;")
        except Exception:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise
    con.commit()''')
    ws.put("app/profiles.py", d('''
        COLS = "id, name, email, display_name"


        def get_profile(con, user_id):
            row = con.execute(f"SELECT {COLS} FROM users WHERE id = ?", (user_id,)).fetchone()
            return dict(row) if row else None


        def get_user_by_email(con, email):
            row = con.execute(f"SELECT {COLS} FROM users WHERE lower(email) = lower(?)", (email,)).fetchone()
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
        const ZERO_DECIMAL = new Set(["JPY", "KRW"]);

        function formatPrice(cents, currency = "EUR") {
          const sign = cents < 0 ? "-" : "";
          const abs = Math.abs(cents);
          const group = (n) => String(n).replace(/\\B(?=(\\d{3})+(?!\\d))/g, " ");
          if (ZERO_DECIMAL.has(currency)) return sign + group(abs) + " " + currency;
          return sign + group(Math.floor(abs / 100)) + "," + String(abs % 100).padStart(2, "0") + " " + currency;
        }

        function decode(s) {
          try { return decodeURIComponent(s.replace(/\\+/g, " ")); } catch (e) { return s.replace(/\\+/g, " "); }
        }

        function parseQuery(qs) {
          const out = {};
          for (const pair of qs.replace(/^\\?/, "").split("&")) {
            if (!pair) continue;
            const i = pair.indexOf("=");
            const k = decode(i < 0 ? pair : pair.slice(0, i));
            const v = i < 0 ? "" : decode(pair.slice(i + 1));
            if (Object.prototype.hasOwnProperty.call(out, k)) {
              out[k] = Array.isArray(out[k]) ? out[k].concat([v]) : [out[k], v];
            } else {
              out[k] = v;
            }
          }
          return out;
        }

        module.exports = { formatPrice, parseQuery };
        '''))


@solution
def fix_cd_retry_client(ws):
    ws.put("api/client.py", d('''
        import json
        import time
        import urllib.error
        import urllib.request

        RETRY_STATUS = {429, 502, 503, 504}
        WAITS = (0.1, 0.2, 0.4)


        class ApiError(Exception):
            def __init__(self, status, body):
                super().__init__(f"HTTP {status}: {body[:200]}")
                self.status, self.body = status, body


        def _once(method, url, body, headers):
            data = json.dumps(body).encode() if body is not None else None
            req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json", **headers})
            with urllib.request.urlopen(req, timeout=5) as r:
                return json.loads(r.read() or b"null")


        def _request(method, url, body=None, headers=None, retry=True):
            attempts = 4 if retry else 1
            for i in range(attempts):
                last = i == attempts - 1
                try:
                    return _once(method, url, body, headers or {})
                except urllib.error.HTTPError as e:
                    text = e.read().decode(errors="replace")
                    if e.code not in RETRY_STATUS or last:
                        raise ApiError(e.code, text)
                    wait = WAITS[i]
                    ra = e.headers.get("Retry-After")
                    if ra and ra.strip().isdigit():
                        wait = min(float(ra), 2.0)
                except (urllib.error.URLError, ConnectionError):
                    if last:
                        raise
                    wait = WAITS[i]
                time.sleep(wait)


        def get_json(url):
            return _request("GET", url)


        def post_json(url, body, idempotency_key=None):
            if idempotency_key is None:
                return _request("POST", url, body, retry=False)
            return _request("POST", url, body, {"Idempotency-Key": idempotency_key})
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
