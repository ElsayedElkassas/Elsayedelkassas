#!/usr/bin/env python3
"""Daily bank run for ADAMBARA LTD (Odoo).

What it does, for every bank journal and every currency:
  1. Reads all statement lines that are not reconciled and dated after the lock date.
  2. Reconciles a line with an open invoice/bill when it clearly matches
     (same amount in the same currency, plus same partner or reference).
  3. Pairs transfers between own bank accounts and currency exchanges on the
     transfer account, matched on GBP value, and books any small rate
     difference to exchange gains/losses.
  4. Books known payees with the rules file, or with a clear precedent
     (every earlier booking of that partner went to the same account).
  5. Leaves everything else on the suspense account: new payees, possible
     double payments and transfers whose other side is missing.
  6. Checks: booked lines reconciled, suspense balance equals the open lines,
     transfer account at zero.

It never touches lines on or before the lock date, never changes lock dates
and never changes existing bookings.

Usage:
    python3 adambara_daily_run.py            # book and print a JSON report
    python3 adambara_daily_run.py --dry-run  # only show what it would do
"""
import argparse
import datetime as dt
import json
import re
import sys

from odoo_rpc import Odoo, load_rules

CLIENT = "adambara"
LARGE_GBP = 2000.0


# ---------------------------------------------------------------- helpers
def norm_payee(text):
    t = (text or "").lower()
    t = re.sub(r"[0-9#*:/\-_.]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()[:30]


def add_months(d, n):
    y, m = divmod(d.month - 1 + n, 12)
    y += d.year
    m += 1
    last = [31, 29 if (y % 4 == 0 and (y % 100 or y % 400 == 0)) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1]
    return dt.date(y, m, min(d.day, last))


def deadlines(rules, today):
    c = rules["company"]
    inc = dt.date.fromisoformat(c["incorporation_date"])
    # Confirmation statement: 14 days after the end of each 12-month review
    # period (Companies House counts the period as ending the day before the
    # anniversary, which gives 13 May 2027 for this company, as on the register).
    n = 1
    while True:
        cs = add_months(inc, 12 * n) - dt.timedelta(days=1) + dt.timedelta(days=14)
        if cs >= today:
            break
        n += 1
    # CT600: 12 months after the end of each CT period (max 12 months each).
    first_end = dt.date.fromisoformat(c["first_accounts_made_up_to"])
    periods = []
    ann1 = add_months(inc, 12)
    if first_end > ann1 - dt.timedelta(days=1):
        periods += [ann1 - dt.timedelta(days=1), first_end]
    else:
        periods.append(first_end)
    mm, dd = map(int, c["accounting_reference_date"].split("-"))
    y = first_end.year + 1
    while len(periods) < 30:
        periods.append(dt.date(y, mm, dd))
        y += 1
    ct = next(add_months(p, 12) for p in periods if add_months(p, 12) >= today)
    return {
        "confirmation_statement": {"date": cs.isoformat(), "days": (cs - today).days},
        "ct600": {"date": ct.isoformat(), "days": (ct - today).days},
    }


# ---------------------------------------------------------------- main run
class Run:
    def __init__(self, dry):
        self.rules = load_rules(CLIENT)
        self.x = Odoo(CLIENT, self.rules)
        self.dry = dry
        x = self.x
        a = self.rules["accounts"]
        self.SUSP, self.TR, self.FX = x.account_id(a["suspense"]), x.account_id(a["transfer"]), x.account_id(a["fx"])
        comp = x("res.company", "read", [1], fields=["fiscalyear_lock_date", "hard_lock_date", "currency_exchange_journal_id"])[0]
        locks = [comp[k] for k in ("fiscalyear_lock_date", "hard_lock_date") if comp[k]]
        self.lock = max(locks) if locks else None
        self.fx_journal = comp["currency_exchange_journal_id"][0]
        self.journals = {j["id"]: j for j in x("account.journal", "search_read", [["type", "=", "bank"]],
                                              fields=["code", "name", "currency_id", "default_account_id"])}
        self.liq = {j["default_account_id"][0] for j in self.journals.values()}
        self.acc_by_code = {}
        self.booked, self.left, self.unusual = [], [], []

    # -- data
    def acc(self, code):
        if code not in self.acc_by_code:
            self.acc_by_code[code] = self.x.account_id(code)
        return self.acc_by_code[code]

    def open_lines(self):
        dom = [["is_reconciled", "=", False], ["journal_id", "in", list(self.journals)]]
        if self.lock:
            dom.append(["date", ">", self.lock])
        L = self.x("account.bank.statement.line", "search_read", dom,
                   fields=["date", "journal_id", "amount", "payment_ref", "partner_id", "partner_name", "move_id"], order="date,id")
        if not L:
            return []
        mls = self.x("account.move.line", "search_read", [["move_id", "in", [l["move_id"][0] for l in L]]],
                     fields=["move_id", "account_id", "balance", "reconciled"])
        for l in L:
            mine = [m for m in mls if m["move_id"][0] == l["move_id"][0]]
            bank = [m for m in mine if m["account_id"][0] in self.liq]
            susp = [m for m in mine if m["account_id"][0] == self.SUSP]
            j = self.journals[l["journal_id"][0]]
            l["gbp"] = round(sum(m["balance"] for m in bank), 2)
            l["susp_ids"] = [m["id"] for m in susp]
            l["code"] = j["code"]
            l["cur"] = (j["currency_id"] or [0, self.rules["company_currency"]])[1]
            l["payee"] = (l["partner_id"] or [0, ""])[1] or l["partner_name"] or ""
            l["text"] = f'{l["payee"]} | {l["payment_ref"] or ""}'.lower()
        return [l for l in L if l["susp_ids"]]

    # -- booking primitives
    def book(self, l, account_id, partner_id=None, label=""):
        """Move the suspense line of a statement line to another account."""
        if self.dry:
            return
        mid = l["move_id"][0]
        self.x("account.move", "button_draft", [mid])
        vals = {"account_id": account_id}
        if partner_id:
            vals["partner_id"] = partner_id
        self.x("account.move.line", "write", l["susp_ids"], vals)
        self.x("account.move", "action_post", [mid])

    def new_line_on(self, l, account_id):
        return self.x("account.move.line", "search", [["move_id", "=", l["move_id"][0]], ["account_id", "=", account_id]])

    def reconcile(self, ids):
        if not self.dry and ids:
            self.x("account.move.line", "reconcile", ids)

    def fx_writeoff(self, line_id, date):
        r = self.x("account.move.line", "read", [line_id], fields=["amount_residual", "reconciled"])[0]
        res = round(r["amount_residual"], 2)
        if r["reconciled"] or not res:
            return 0.0
        m = self.x("account.move", "create", {"journal_id": self.fx_journal, "date": date, "ref": "Exchange difference on own transfer", "line_ids": [
            (0, 0, {"name": "Exchange difference", "account_id": self.TR, "debit": max(-res, 0), "credit": max(res, 0)}),
            (0, 0, {"name": "Exchange difference", "account_id": self.FX, "debit": max(res, 0), "credit": max(-res, 0)})]})
        self.x("account.move", "action_post", [m])
        self.reconcile([line_id] + self.x("account.move.line", "search", [["move_id", "=", m], ["account_id", "=", self.TR]]))
        return res

    def record(self, l, how, account_label):
        self.booked.append({"_id": l["id"], "date": l["date"], "journal": l["code"], "payee": l["payee"] or (l["payment_ref"] or "")[:40],
                            "amount": l["amount"], "currency": l["cur"], "gbp": l["gbp"], "how": how, "account": account_label})

    def leave(self, l, reason):
        self.left.append({"date": l["date"], "journal": l["code"], "payee": l["payee"] or "", "ref": (l["payment_ref"] or "")[:80],
                          "amount": l["amount"], "currency": l["cur"], "gbp": l["gbp"], "reason": reason})

    # -- step 2: invoices and bills
    def match_invoices(self, lines):
        moves = self.x("account.move", "search_read", [["state", "=", "posted"],
                       ["move_type", "in", ["out_invoice", "in_invoice", "out_refund", "in_refund"]],
                       ["payment_state", "in", ["not_paid", "partial"]]],
                       fields=["name", "ref", "partner_id", "currency_id", "amount_residual", "move_type"])
        done = []
        for l in lines:
            inbound = l["amount"] > 0
            cands = [m for m in moves if m["currency_id"][1] == l["cur"] and abs(m["amount_residual"] - abs(l["amount"])) < 0.005
                     and ((m["move_type"] in ("out_invoice", "in_refund")) == inbound)]
            def strong(m):
                pname = (m["partner_id"] or [0, ""])[1].lower()
                same_partner = (l["partner_id"] and m["partner_id"] and l["partner_id"][0] == m["partner_id"][0]) or (pname and pname in l["text"])
                refs = [r for r in (m["name"], m["ref"]) if r and len(r) >= 4]
                return same_partner or any(r.lower() in l["text"] for r in refs)
            cands = [m for m in cands if strong(m)]
            if len(cands) != 1:
                continue
            m = cands[0]
            term = self.x("account.move.line", "search_read", [["move_id", "=", m["id"]], ["reconciled", "=", False],
                          ["account_id.account_type", "in", ["asset_receivable", "liability_payable"]]], fields=["account_id", "partner_id"])
            if len(term) != 1:
                continue
            self.book(l, term[0]["account_id"][0], (term[0]["partner_id"] or [None])[0])
            if not self.dry:
                self.reconcile(self.new_line_on(l, term[0]["account_id"][0]) + [term[0]["id"]])
            moves.remove(m)
            self.record(l, f'matched to {m["name"]}', term[0]["account_id"][1])
            done.append(l["id"])
        return done

    # -- step 3a: own transfers and currency exchanges
    def is_transfer(self, l):
        ref, payee = (l["payment_ref"] or "").lower(), (l["payee"] or "").lower()
        if ref.startswith("fee"):
            return False  # the fee on a transfer is a bank fee
        if any(n.lower() in payee for n in self.rules["own_names"]):
            return True
        return any(re.search(p, ref) for p in self.rules["transfer_patterns"])

    def match_transfers(self, lines):
        tm = self.rules["transfer_match"]
        done = set()
        trans = [l for l in lines if self.is_transfer(l)]
        def close(a, b):
            if a["journal_id"][0] == b["journal_id"][0] or (a["amount"] > 0) == (b["amount"] > 0):
                return None
            dd = abs((dt.date.fromisoformat(a["date"]) - dt.date.fromisoformat(b["date"])).days)
            if dd > tm["days"]:
                return None
            if a["cur"] == b["cur"]:
                return (dd, 0) if abs(abs(a["amount"]) - abs(b["amount"])) < 0.005 else None
            diff = abs(abs(a["gbp"]) - abs(b["gbp"]))
            tol = max(tm["tolerance_min_gbp"], abs(a["gbp"]) * tm["tolerance_pct"] / 100)
            return (dd, diff) if diff <= tol else None
        for a in trans:
            if a["id"] in done:
                continue
            # the other side must look like a transfer too, or be a line no payee rule claims
            pool = [b for b in lines if b["id"] not in done and b["id"] != a["id"] and (self.is_transfer(b) or not self.rule_for(b))]
            opts = [(close(a, b), b) for b in pool]
            opts = sorted([o for o in opts if o[0] is not None], key=lambda o: o[0])
            if not opts:
                continue
            b = opts[0][1]
            self.book(a, self.TR)
            self.book(b, self.TR)
            fx = 0.0
            if not self.dry:
                la, lb = self.new_line_on(a, self.TR), self.new_line_on(b, self.TR)
                self.reconcile(la + lb)
                fx = self.fx_writeoff(la[0], max(a["date"], b["date"])) + self.fx_writeoff(lb[0], max(a["date"], b["date"]))
            for l in (a, b):
                self.record(l, f'own transfer, paired with {b["code"] if l is a else a["code"]}' + (f", fx {fx:+.2f} GBP" if fx and l is b else ""), "122001 Funds in Transit")
                done.add(l["id"])
        # other side already on the transfer account (booked earlier, still open)?
        open_tr = self.x("account.move.line", "search_read", [["account_id", "=", self.TR], ["reconciled", "=", False],
                         ["parent_state", "=", "posted"]], fields=["balance", "date", "amount_residual"])
        for a in trans:
            if a["id"] in done:
                continue
            tol = max(tm["tolerance_min_gbp"], abs(a["gbp"]) * tm["tolerance_pct"] / 100)
            c = [t for t in open_tr if (t["amount_residual"] > 0) == (a["gbp"] > 0) and abs(abs(t["amount_residual"]) - abs(a["gbp"])) <= tol
                 and abs((dt.date.fromisoformat(a["date"]) - dt.date.fromisoformat(t["date"])).days) <= tm["days"]]
            if len(c) != 1:
                continue
            self.book(a, self.TR)
            if not self.dry:
                la = self.new_line_on(a, self.TR)
                self.reconcile(la + [c[0]["id"]])
                self.fx_writeoff(la[0], a["date"])
            open_tr.remove(c[0])
            self.record(a, "own transfer, paired with earlier booking", "122001 Funds in Transit")
            done.add(a["id"])
        for a in trans:
            if a["id"] not in done:
                self.leave(a, "transfer: other side missing")
                done.add(a["id"])
        return done

    # -- step 3b: payee rules and precedent
    def rule_for(self, l):
        for r in self.rules["rules"]:
            if r.get("sign") == "in" and l["amount"] < 0 or r.get("sign") == "out" and l["amount"] > 0:
                continue
            if r.get("journals") and l["code"] not in r["journals"]:
                continue
            texts = [(l["payment_ref"] or "").lower(), (l["payee"] or "").lower(), l["text"]]
            if any(re.search(p, t) for p in r["match"] for t in texts):
                return r
        return None

    def precedent(self, l):
        if not l["partner_id"]:
            return None
        pid = l["partner_id"][0]
        prev = self.x("account.bank.statement.line", "search_read", [["partner_id", "=", pid], ["is_reconciled", "=", True]], fields=["move_id"])
        accs = set()
        if prev:
            for m in self.x("account.move.line", "search_read", [["move_id", "in", [p["move_id"][0] for p in prev]]], fields=["account_id"]):
                if m["account_id"][0] not in self.liq:
                    accs.add(tuple(m["account_id"]))
        for m in self.x("account.move.line", "search_read", [["partner_id", "=", pid], ["parent_state", "=", "posted"],
                        ["move_id.move_type", "in", ["in_invoice", "in_refund"]], ["display_type", "=", "product"]], fields=["account_id"]):
            accs.add(tuple(m["account_id"]))
        accs = {a for a in accs if a[0] not in (self.SUSP, self.TR, self.FX)}
        if accs:
            types = {r["id"]: r["account_type"] for r in self.x("account.account", "read", [a[0] for a in accs], fields=["account_type"])}
            accs = {a for a in accs if types[a[0]] not in ("asset_receivable", "liability_payable")}
        return accs.pop() if len(accs) == 1 else None

    def is_duplicate(self, l):
        dc = self.rules["duplicate_check"]
        if abs(l["gbp"]) < dc["min_amount_gbp"]:
            return False
        d = dt.date.fromisoformat(l["date"])
        near = self.x("account.bank.statement.line", "search_read", [["journal_id", "=", l["journal_id"][0]], ["amount", "=", l["amount"]],
                      ["id", "!=", l["id"]], ["date", ">=", (d - dt.timedelta(days=dc["days"])).isoformat()],
                      ["date", "<=", (d + dt.timedelta(days=dc["days"])).isoformat()]], fields=["payment_ref", "partner_id", "partner_name"])
        me = norm_payee(l["payee"] or l["payment_ref"])
        return any(norm_payee((n["partner_id"] or [0, ""])[1] or n["partner_name"] or n["payment_ref"]) == me for n in near)

    def apply_rules(self, lines, skip):
        for l in lines:
            if l["id"] in skip:
                continue
            if self.is_duplicate(l):
                self.leave(l, "possible double payment")
                self.unusual.append(f'Possible double payment: {l["payee"] or l["payment_ref"]} {l["amount"]} {l["cur"]} on {l["date"]} ({l["code"]})')
                continue
            r = self.rule_for(l)
            if r:
                aid = self.acc(r["account"])
                self.book(l, aid)
                self.record(l, f'rule: {r["name"]}', r["account"])
                continue
            p = self.precedent(l)
            if p:
                self.book(l, p[0])
                self.record(l, "same as earlier bookings of this payee", p[1])
                continue
            self.leave(l, "new payee / no clear precedent")

    # -- step 6: checks
    def checks(self):
        susp = self.x("account.move.line", "search_read", [["account_id", "=", self.SUSP], ["parent_state", "=", "posted"]], fields=["balance"])
        tr = self.x("account.move.line", "search_read", [["account_id", "=", self.TR], ["parent_state", "=", "posted"]], fields=["balance", "reconciled"])
        still = self.open_lines()
        susp_bal = round(sum(m["balance"] for m in susp), 2)
        expected = round(-sum(l["gbp"] for l in still), 2)
        bad = []
        if not self.dry:
            ids = [b["_id"] for b in self.booked]
            if ids:
                bad = [r["id"] for r in self.x("account.bank.statement.line", "read", ids, fields=["is_reconciled"]) if not r["is_reconciled"]]
        return {
            "suspense_balance_gbp": susp_bal,
            "open_lines_gbp": expected,
            "suspense_ok": abs(susp_bal - expected) < 0.01,
            "transfer_balance_gbp": round(sum(m["balance"] for m in tr), 2),
            "transfer_open_lines": sum(1 for m in tr if not m["reconciled"]),
            "booked_not_reconciled": bad,
        }

    def run(self):
        lines = self.open_lines()
        ids_before = {l["id"] for l in lines}
        done = set(self.match_invoices(lines))
        rest = [l for l in lines if l["id"] not in done]
        done |= self.match_transfers(rest)
        self.apply_rules(rest, done)
        for l in self.left:
            if abs(l["gbp"]) >= LARGE_GBP:
                self.unusual.append(f'Large amount on suspense: {l["payee"] or l["ref"]} {l["amount"]} {l["currency"]} on {l["date"]}')
        for b in self.booked:
            if abs(b["gbp"]) >= LARGE_GBP:
                self.unusual.append(f'Large amount booked: {b["payee"]} {b["amount"]} {b["currency"]} on {b["date"]} ({b["account"]})')
        today = dt.date.today()
        report = {
            "today": today.isoformat(),
            "first_working_day_of_month": first_working_day(today),
            "dry_run": self.dry,
            "lock_date": self.lock,
            "open_lines_found": len(ids_before),
            "booked": self.booked,
            "still_on_suspense": self.left,
            "unusual": self.unusual,
            "checks": self.checks(),
            "deadlines": deadlines(self.rules, today),
        }
        for b in report["booked"]:
            b.pop("_id", None)
        return report


def first_working_day(d):
    f = d.replace(day=1)
    while f.weekday() >= 5:
        f += dt.timedelta(days=1)
    return d == f


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    json.dump(Run(a.dry_run).run(), sys.stdout, indent=2, default=str)
    print()
