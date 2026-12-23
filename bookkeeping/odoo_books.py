"""Shared helpers for the bookkeeping scripts.

The API key is never stored in this repository. It is read from the
environment variable named in the rules file (default ODOO_API_KEY).
"""
import datetime as dt
import json
import os
import re
import urllib.request


class Odoo:
    def __init__(self, cfg):
        o = cfg["odoo"]
        self.url = o["url"].rstrip("/")
        self.db = o["db"]
        self.username = o.get("username") or os.environ.get(o.get("username_env", "ODOO_USERNAME"), "")
        self.key = os.environ.get(o.get("api_key_env", "ODOO_API_KEY"))
        if not self.key:
            raise SystemExit(f"Set {o.get('api_key_env', 'ODOO_API_KEY')} first.")
        self.uid = self._rpc("common", "authenticate", [self.db, self.username, self.key, {}])
        if not self.uid:
            raise SystemExit("Odoo authentication failed.")

    def _rpc(self, service, method, args):
        body = {"jsonrpc": "2.0", "method": "call",
                "params": {"service": service, "method": method, "args": args}}
        req = urllib.request.Request(self.url + "/jsonrpc", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=120) as r:
            res = json.load(r)
        if "error" in res:
            err = res["error"].get("data", {}).get("message") or res["error"].get("message")
            raise RuntimeError(err)
        return res.get("result")

    def call(self, model, method, *args, **kw):
        return self._rpc("object", "execute_kw",
                         [self.db, self.uid, self.key, model, method, list(args), kw])


def load_rules(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_rules(path, cfg):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
        f.write("\n")


def account_ids(odoo, codes):
    rows = odoo.call("account.account", "search_read", [("code", "in", list(codes))], fields=["code"])
    return {r["code"]: r["id"] for r in rows}


def lock_date(odoo):
    c = odoo.call("res.company", "read", [1], fields=["fiscalyear_lock_date", "hard_lock_date"])[0]
    dates = [d for d in (c.get("fiscalyear_lock_date"), c.get("hard_lock_date")) if d]
    return max(dates) if dates else "1900-01-01"


def match_rule(cfg, ref, amount):
    for r in cfg["rules"]:
        d = r.get("direction")
        if d == "in" and amount <= 0:
            continue
        if d == "out" and amount >= 0:
            continue
        if re.search(r["pattern"], ref or "", re.I):
            return r
    return None


def is_transfer(cfg, ref):
    return any(re.search(p, ref or "", re.I) for p in cfg["transfer_patterns"])


# ---------- statutory deadlines ----------

def _add_years(d, n):
    try:
        return d.replace(year=d.year + n)
    except ValueError:  # 29 Feb
        return d.replace(year=d.year + n, day=28)


def deadlines(cfg, today=None):
    """Next confirmation statement and CT600 due dates that have not passed."""
    today = today or dt.date.today()
    inc = dt.date.fromisoformat(cfg["company_facts"]["incorporation_date"])
    mm, dd = map(int, cfg["company_facts"]["year_end"].split("-"))

    # Confirmation statement: review period ends on each anniversary (Companies House
    # shows the day before the anniversary); filing due 14 days after it.
    cs = None
    for n in range(1, 60):
        due = _add_years(inc, n) - dt.timedelta(days=1) + dt.timedelta(days=14)
        if due >= today:
            cs = due
            break

    # Corporation Tax periods: max 12 months each, starting at incorporation.
    ct_dues = []
    start = inc
    first = cfg["company_facts"].get("first_accounts_end")
    if first:
        ye = dt.date.fromisoformat(first)
    else:  # default: first year end on or after the first anniversary
        ye = dt.date(inc.year, mm, dd)
        while ye < _add_years(inc, 1) - dt.timedelta(days=1):
            ye = _add_years(ye, 1)
    for _ in range(60):
        limit = _add_years(start, 1) - dt.timedelta(days=1)
        end = min(ye, limit)
        ct_dues.append(_add_years(end, 1))
        start = end + dt.timedelta(days=1)
        if end == ye:
            ye = _add_years(ye, 1)
    ct = min(d for d in ct_dues if d >= today)
    return cs, ct


def deadline_lines(cfg, today=None):
    today = today or dt.date.today()
    cs, ct = deadlines(cfg, today)
    fmt = lambda d: d.strftime("%-d %B %Y")
    return [f"- Confirmation statement: {fmt(cs)} ({(cs - today).days} days)",
            f"- CT600: {fmt(ct)} ({(ct - today).days} days)"]
