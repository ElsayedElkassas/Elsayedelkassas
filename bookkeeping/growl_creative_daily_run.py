#!/usr/bin/env python3
"""Daily bank booking run for Growl Creative Ltd (Odoo, XML-RPC).

Credentials come from the environment, never from this repo:
    ODOO_API_KEY   RPC-scoped API key (required)
    ODOO_URL, ODOO_DB, ODOO_USERNAME  optional, default to the rules file

Usage:
    python3 bookkeeping/growl_creative_daily_run.py            # book and report (JSON on stdout)
    python3 bookkeeping/growl_creative_daily_run.py --dry-run  # only show what would happen

What it does, in order, for every unreconciled bank line after the lock date:
  1. Match an open bill/invoice (same currency, same amount, partner or reference in the bank text).
  2. Pair transfers/exchanges between the company's own accounts, book both sides on the
     transfer account and reconcile them there (rate differences go to exchange gains/losses).
  3. Book known payees with the account from the rules file.
  4. Leave everything else on the Bank Suspense Account (new payee, possible double payment,
     transfer without its other side).
It never changes lock dates or existing bookings.
"""
import datetime as dt
import json
import os
import re
import sys
import xmlrpc.client

HERE = os.path.dirname(os.path.abspath(__file__))
RULES_PATH = os.path.join(HERE, "growl_creative_rules.json")


# ---------------------------------------------------------------- connection
class Odoo:
    def __init__(self, cfg):
        o = cfg["odoo"]
        self.url = os.environ.get("ODOO_URL", o["url"]).rstrip("/")
        self.db = os.environ.get("ODOO_DB", o["db"])
        user = os.environ.get("ODOO_USERNAME", o["username"])
        self.key = os.environ["ODOO_API_KEY"]
        common = xmlrpc.client.ServerProxy(f"{self.url}/xmlrpc/2/common")
        self.uid = common.authenticate(self.db, user, self.key, {})
        if not self.uid:
            raise RuntimeError("Odoo authentication failed")
        self.m = xmlrpc.client.ServerProxy(f"{self.url}/xmlrpc/2/object", allow_none=True)

    def x(self, model, method, *args, **kw):
        return self.m.execute_kw(self.db, self.uid, self.key, model, method, list(args), kw)

    def act(self, model, method, *args):
        """Call a method that returns None (Odoo cannot marshal None back)."""
        try:
            return self.x(model, method, *args)
        except xmlrpc.client.Fault as e:
            if "cannot marshal None" in str(e):
                return None
            raise


def load_rules():
    with open(RULES_PATH) as f:
        return json.load(f)


# ---------------------------------------------------------------- helpers
def norm(s):
    return " ".join((s or "").lower().split())


def account_ids(od, codes):
    res = od.x("account.account", "search_read", [["code", "in", list(codes)]], fields=["code"])
    return {a["code"]: a["id"] for a in res}


def partner_id(od, name, cache={}):
    if not name:
        return None
    if name not in cache:
        r = od.x("res.partner", "search", [["name", "=", name]], limit=1)
        cache[name] = r[0] if r else None
    return cache[name]


def other_lines(od, move_id):
    return od.x("account.move.line", "search", [["move_id", "=", move_id], ["account_id.account_type", "!=", "asset_cash"]])


def gbp_value(od, line):
    """GBP value of a bank line = balance of its bank-account move line."""
    r = od.x("account.move.line", "search_read",
             [["move_id", "=", line["move_id"][0]], ["account_id.account_type", "=", "asset_cash"]], fields=["balance"])
    return round(sum(a["balance"] for a in r), 2)


def book_to_account(od, line, acc_id, pid=None):
    if pid:
        od.act("account.bank.statement.line", "set_partner_bank_statement_line", [line["id"]], pid)
    od.act("account.bank.statement.line", "set_account_bank_statement_line", [line["id"]], other_lines(od, line["move_id"][0]), acc_id)


def is_reconciled(od, line_id):
    return od.x("account.bank.statement.line", "read", [line_id], fields=["is_reconciled"])[0]["is_reconciled"]


# ---------------------------------------------------------------- deadlines
def add_months(d, n):
    y, m = divmod(d.month - 1 + n, 12)
    y += d.year
    m += 1
    last = [31, 29 if y % 4 == 0 and (y % 100 or y % 400 == 0) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1]
    return dt.date(y, m, min(d.day, last))


def deadlines(cfg, today):
    c = cfg["company"]
    inc = dt.date.fromisoformat(c["incorporation_date"])
    # Confirmation statement: review period ends the day before each anniversary, due 14 days later
    cs = None
    for n in range(1, 50):
        due = add_months(inc, 12 * n) - dt.timedelta(days=1) + dt.timedelta(days=14)
        if due >= today:
            cs = due
            break
    # CT periods: max 12 months; first accounts may be longer than 12 months
    first_end = dt.date.fromisoformat(c["first_accounts_end"])
    periods = []
    start = inc
    while add_months(start, 12) - dt.timedelta(days=1) < first_end:
        end = add_months(start, 12) - dt.timedelta(days=1)
        periods.append(end)
        start = end + dt.timedelta(days=1)
    periods.append(first_end)
    end = first_end
    for _ in range(40):
        end = add_months(end + dt.timedelta(days=1), 12) - dt.timedelta(days=1)
        periods.append(end)
    ct = next(add_months(p, 12) for p in periods if add_months(p, 12) >= today)
    return {"confirmation_statement": [cs.isoformat(), (cs - today).days],
            "ct600": [ct.isoformat(), (ct - today).days]}


def first_working_day_of_month(today):
    d = today.replace(day=1)
    while d.weekday() >= 5:
        d += dt.timedelta(days=1)
    return d == today


# ---------------------------------------------------------------- main steps
def open_lines(od, lock):
    return od.x("account.bank.statement.line", "search_read",
                [["is_reconciled", "=", False], ["date", ">", lock]],
                fields=["date", "amount", "payment_ref", "partner_id", "journal_id", "currency_id", "move_id"], order="date,id")


def match_document(od, line):
    """Find exactly one open bill/invoice that clearly matches this payment."""
    amt = abs(line["amount"])
    types = ["in_invoice", "out_refund"] if line["amount"] < 0 else ["out_invoice", "in_refund"]
    docs = od.x("account.move", "search_read",
                [["state", "=", "posted"], ["move_type", "in", types], ["payment_state", "in", ["not_paid", "partial"]],
                 ["currency_id", "=", line["currency_id"][0]]],
                fields=["name", "ref", "partner_id", "amount_residual"])
    text = norm(line["payment_ref"])
    hits = []
    for d in docs:
        if abs(d["amount_residual"] - amt) > 0.005:
            continue
        ref_ok = d["ref"] and norm(d["ref"]) in text
        pname = norm(d["partner_id"][1]) if d["partner_id"] else ""
        words = [w for w in re.split(r"[^a-z0-9]+", pname) if len(w) >= 4]
        partner_ok = (line["partner_id"] and d["partner_id"] and line["partner_id"][0] == d["partner_id"][0]) or any(w in text for w in words)
        if ref_ok or partner_ok:
            hits.append(d)
    return hits[0] if len(hits) == 1 else None


def reconcile_with_document(od, line, doc):
    ttype = ["liability_payable", "asset_receivable"]
    aml = od.x("account.move.line", "search", [["move_id", "=", doc["id"]], ["account_id.account_type", "in", ttype], ["reconciled", "=", False]])
    od.act("account.bank.statement.line", "set_line_bank_statement_line", [line["id"]], aml)


def settle_fx_residual(od, line, acc):
    """After matching, a few pence of rate difference can stay on suspense: move it to FX."""
    rest = od.x("account.move.line", "search", [["move_id", "=", line["move_id"][0]], ["account_id", "=", acc["suspense"]]])
    if rest:
        od.act("account.bank.statement.line", "set_account_bank_statement_line", [line["id"]], rest, acc["fx"])


def is_transfer(cfg, ref):
    r = norm(ref)
    return any(re.search(p, r) for p in cfg["transfer_patterns"])


def pair_transfers(od, cfg, lines):
    """Pair transfer lines (opposite sign, other journal, close date, close GBP value)."""
    cands = [l for l in lines if is_transfer(cfg, l["payment_ref"])]
    for l in cands:
        l["_gbp"] = gbp_value(od, l)
    used, pairs = set(), []
    for a in cands:
        if a["id"] in used or a["amount"] >= 0:
            continue
        best = None
        for b in cands:
            if b["id"] in used or b["amount"] <= 0 or b["journal_id"][0] == a["journal_id"][0]:
                continue
            days = abs((dt.date.fromisoformat(a["date"]) - dt.date.fromisoformat(b["date"])).days)
            if days > cfg["transfer_pair_days"]:
                continue
            diff = abs(abs(a["_gbp"]) - abs(b["_gbp"]))
            if diff > abs(a["_gbp"]) * cfg["transfer_pair_tolerance_pct"] / 100 + 0.05:
                continue
            if best is None or diff < best[0]:
                best = (diff, b)
        if best:
            used.update([a["id"], best[1]["id"]])
            pairs.append((a, best[1]))
    unpaired = [l for l in cands if l["id"] not in used]
    return pairs, unpaired


def book_transfer_pair(od, acc, a, b):
    for l in (a, b):
        book_to_account(od, l, acc["transfer"])
    fit = od.x("account.move.line", "search", [["move_id", "in", [a["move_id"][0], b["move_id"][0]]], ["account_id", "=", acc["transfer"]]])
    od.act("account.move.line", "reconcile", fit)
    left = od.x("account.move.line", "search_read", [["id", "in", fit], ["reconciled", "=", False]],
                fields=["amount_residual", "amount_residual_currency", "currency_id", "date"])
    resid = round(sum(r["amount_residual"] for r in left), 2)
    if left and abs(resid) >= 0.01:
        cur = left[0]["currency_id"][0]
        resid_cur = round(sum(r["amount_residual_currency"] for r in left), 2)
        date = max(a["date"], b["date"])
        misc = od.x("account.journal", "search", [["type", "=", "general"], ["code", "=", "MISC"]], limit=1)[0]
        mv = od.x("account.move", "create", {
            "move_type": "entry", "journal_id": misc, "date": date,
            "ref": f"Exchange difference on transfer: {a['payment_ref'][:40]}",
            "line_ids": [
                (0, 0, {"name": "Exchange difference on transfer", "account_id": acc["transfer"], "currency_id": cur,
                        "amount_currency": -resid_cur, "debit": max(-resid, 0), "credit": max(resid, 0)}),
                (0, 0, {"name": "Exchange difference on transfer", "account_id": acc["fx"], "currency_id": cur,
                        "amount_currency": resid_cur, "debit": max(resid, 0), "credit": max(-resid, 0)}),
            ]})
        od.act("account.move", "action_post", [mv])
        extra = od.x("account.move.line", "search", [["move_id", "=", mv], ["account_id", "=", acc["transfer"]]])
        od.act("account.move.line", "reconcile", [r["id"] for r in left] + extra)
    return resid


def find_rule(cfg, line):
    text = norm(line["payment_ref"])
    direction = "in" if line["amount"] > 0 else "out"
    for r in cfg["rules"]:
        if r["dir"] == direction and r["match"] in text:
            return r
    return None


def duplicates(lines):
    seen, dup = {}, set()
    for l in lines:
        k = (l["journal_id"][0], l["date"], l["amount"], norm(l["payment_ref"]))
        if k in seen:
            dup.update([seen[k], l["id"]])
        seen[k] = l["id"]
    return dup


def run(dry=False):
    cfg = load_rules()
    od = Odoo(cfg)
    today = dt.date.today()
    comp = od.x("res.company", "search_read", [], fields=["fiscalyear_lock_date"], limit=1)[0]
    lock = comp["fiscalyear_lock_date"] or "1900-01-01"
    acc_codes = account_ids(od, list(cfg["accounts"].values()) + [r["account"] for r in cfg["rules"]])
    acc = {k: acc_codes[v] for k, v in cfg["accounts"].items()}

    lines = open_lines(od, lock)
    booked, suspense = [], []
    dup = duplicates(lines)

    # 1. transfers between own accounts
    pairs, unpaired = pair_transfers(od, cfg, lines)
    done = set()
    for a, b in pairs:
        resid = 0.0 if dry else book_transfer_pair(od, acc, a, b)
        booked.append({"date": a["date"], "text": a["payment_ref"], "amount": a["amount"], "currency": a["currency_id"][1],
                       "how": f"transfer to {b['journal_id'][1]} ({b['amount']} {b['currency_id'][1]}), FX {resid:+.2f} GBP"})
        done.update([a["id"], b["id"]])
    for l in unpaired:
        suspense.append({**brief(l), "reason": "transfer without its other side"})
        done.add(l["id"])

    # 2. documents and 3. rules
    for l in lines:
        if l["id"] in done:
            continue
        if l["id"] in dup:
            suspense.append({**brief(l), "reason": "possible double payment"})
            continue
        rule = find_rule(cfg, l)
        doc = match_document(od, l)
        if doc:
            if not dry:
                reconcile_with_document(od, l, doc)
                if not is_reconciled(od, l["id"]):
                    settle_fx_residual(od, l, acc)
            booked.append({**brief(l), "how": f"matched with {doc['name']}"})
            continue
        if rule:
            if not dry:
                book_to_account(od, l, acc_codes[rule["account"]], partner_id(od, rule.get("partner")))
            booked.append({**brief(l), "how": f"rule '{rule['match']}' -> {rule['account']}"})
            continue
        suspense.append({**brief(l), "reason": "new payee, no precedent"})

    for s in suspense:
        s["gbp"] = abs(gbp_value(od, {"move_id": [s["move_id"]]}))

    # checks
    not_rec = [] if dry else [b for b in booked if "id" in b and not is_reconciled(od, b["id"])]
    left = open_lines(od, lock)
    left_gbp = round(sum(gbp_value(od, l) for l in left), 2)
    susp_bal = round(-sum(r["balance"] for r in od.x("account.move.line", "search_read",
                     [["account_id", "=", acc["suspense"]], ["date", ">", lock], ["parent_state", "=", "posted"]], fields=["balance"])), 2)
    fit_bal = round(sum(r["balance"] for r in od.x("account.move.line", "search_read",
                    [["account_id", "=", acc["transfer"]], ["date", ">", lock], ["parent_state", "=", "posted"]], fields=["balance"])), 2)

    large = [b for b in booked + suspense if abs(b.get("gbp") or 0) >= cfg["large_amount_gbp"] or abs(b["amount"]) >= cfg["large_amount_gbp"]]
    return {
        "today": today.isoformat(), "lock_date": lock, "dry_run": dry,
        "booked": booked, "suspense": suspense,
        "checks": {"booked_not_reconciled": not_rec, "open_lines_gbp": left_gbp, "suspense_balance_gbp": susp_bal,
                   "suspense_matches_open_lines": abs(left_gbp - susp_bal) < 0.02, "transfer_account_gbp": fit_bal},
        "large_amounts": large, "possible_duplicates": [s for s in suspense if s["reason"] == "possible double payment"],
        "first_working_day_of_month": first_working_day_of_month(today),
        "deadlines": deadlines(cfg, today),
    }


def brief(l):
    return {"id": l["id"], "move_id": l["move_id"][0], "date": l["date"], "text": l["payment_ref"], "amount": l["amount"],
            "currency": l["currency_id"][1], "journal": l["journal_id"][1]}


if __name__ == "__main__":
    print(json.dumps(run(dry="--dry-run" in sys.argv), indent=2, ensure_ascii=False))
