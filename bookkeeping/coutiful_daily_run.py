#!/usr/bin/env python3
"""Daily bank booking run for COUTIFUL LIMITED.

Order per open bank line (dated after the lock date):
  1. possible duplicate            -> leave on suspense, report
  2. internal transfer / exchange  -> both sides on the transfer account, reconcile
  3. open bill or invoice matches  -> reconcile with it
  4. payee rule (rules json)       -> book on the rule's account
  5. precedent (same payee before) -> book like last time
  6. anything else                 -> leave on suspense, report

Dry run by default; pass --apply to book. Prints a JSON report.
Never changes lock dates or lines on/before the lock date.

Usage:
    python3 bookkeeping/coutiful_daily_run.py            # dry run
    python3 bookkeeping/coutiful_daily_run.py --apply
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from odoo_rpc import Odoo  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
RULES_FILE = os.path.join(HERE, "coutiful_rules.json")


def norm(ref):
    """Payee key: lowercase, no reference numbers or punctuation."""
    ref = (ref or "").lower()
    # keep "fee" so a Wise fee line never becomes precedent for its transfer
    ref = re.sub(r"fee-transfer-\d+", " fee ", ref)
    ref = re.sub(r"transfer-\d+", " ", ref)
    ref = re.sub(r"[0-9]+", " ", ref)
    ref = re.sub(r"[^a-z]+", " ", ref)
    words = ref.split()
    key = " ".join(words[:4])
    return key + " fee" if "fee" in words[4:] else key


class Run:
    def __init__(self, apply):
        self.apply = apply
        self.od = Odoo()
        with open(RULES_FILE) as fh:
            self.cfg = json.load(fh)
        acc = self.cfg["accounts"]
        self.acc = {k: self.od.account_id(v) for k, v in acc.items()}
        self.tol = self.cfg["tolerances"]
        comp = self.od.x("res.company", "read", [1], fields=["fiscalyear_lock_date", "hard_lock_date", "currency_id"])[0]
        locks = [d for d in (comp["fiscalyear_lock_date"], comp["hard_lock_date"]) if d]
        self.lock = max(locks) if locks else "1900-01-01"
        self.report = {"date": dt.date.today().isoformat(), "lock_date": self.lock, "applied": apply,
                       "booked": [], "suspense": [], "unusual": [], "checks": {}}
        self._acc_code_cache = {}

    # ---------- helpers ----------
    def code_id(self, code):
        if code not in self._acc_code_cache:
            self._acc_code_cache[code] = self.od.account_id(code)
        return self._acc_code_cache[code]

    def susp_line(self, move_id):
        res = self.od.x("account.move.line", "search_read",
                        [("move_id", "=", move_id), ("account_id", "=", self.acc["bank_suspense"])],
                        fields=["id", "balance"])
        return res[0] if res else None

    def gbp(self, line):
        """GBP value of a statement line (signed like the bank amount)."""
        sl = self.susp_line(line["move_id"][0])
        return -sl["balance"] if sl else line["amount"]

    def info(self, line, extra=None):
        d = {"id": line["id"], "date": line["date"], "journal": line["journal_id"][1],
             "payee": line["payment_ref"], "amount": line["amount"],
             "currency": line["currency"], "gbp": round(line["gbp"], 2)}
        if extra:
            d.update(extra)
        return d

    def book(self, line, account_id, partner_id=None):
        if not self.apply:
            return True
        if partner_id:
            self.od.x("account.bank.statement.line", "write", [line["id"]], {"partner_id": partner_id})
        sl = self.susp_line(line["move_id"][0])
        if not sl:
            return False
        self.od.x("account.bank.statement.line", "set_account_bank_statement_line", [line["id"]], sl["id"], account_id)
        return True

    def writeoff(self, aml_id, partner_id, label):
        """Close a small residual on a creditors/transfer line via the exchange account."""
        aml = self.od.x("account.move.line", "read", [aml_id],
                        fields=["amount_residual", "amount_residual_currency", "currency_id", "account_id", "date"])[0]
        r, rc = aml["amount_residual"], aml["amount_residual_currency"]
        if abs(r) < 0.005 and abs(rc) < 0.005:
            return 0.0
        if abs(r) > self.tol["writeoff_max_gbp"]:
            return None
        date = max(aml["date"], (dt.date.fromisoformat(self.lock) + dt.timedelta(days=1)).isoformat())
        common = {"partner_id": partner_id, "name": label, "currency_id": aml["currency_id"][0]}
        mid = self.od.x("account.move", "create", {
            "journal_id": self.cfg["exchange_journal_id"], "date": date, "ref": label,
            "line_ids": [
                (0, 0, dict(common, account_id=aml["account_id"][0], amount_currency=-rc,
                            debit=max(-r, 0), credit=max(r, 0))),
                (0, 0, dict(common, account_id=self.acc["exchange"], amount_currency=rc,
                            debit=max(r, 0), credit=max(-r, 0)))]})
        self.od.x("account.move", "action_post", [mid])
        wl = self.od.x("account.move.line", "search_read",
                       [("move_id", "=", mid), ("account_id", "=", aml["account_id"][0])], fields=["id"])[0]["id"]
        self.od.x("account.move.line", "reconcile", [wl, aml_id])
        return r

    # ---------- steps ----------
    def load_lines(self):
        lines = self.od.x("account.bank.statement.line", "search_read",
                          [("is_reconciled", "=", False), ("date", ">", self.lock)],
                          fields=["id", "date", "amount", "payment_ref", "journal_id", "move_id",
                                  "partner_id", "currency_id", "foreign_currency_id", "amount_currency"],
                          order="date,id")
        for l in lines:
            l["currency"] = l["currency_id"][1] if l["currency_id"] else "GBP"
            l["gbp"] = self.gbp(l)
        return lines

    def is_duplicate(self, line):
        d = dt.date.fromisoformat(line["date"])
        lo = (d - dt.timedelta(days=self.tol["duplicate_days"])).isoformat()
        hi = (d + dt.timedelta(days=self.tol["duplicate_days"])).isoformat()
        same = self.od.x("account.bank.statement.line", "search_read",
                         [("id", "!=", line["id"]), ("journal_id", "=", line["journal_id"][0]),
                          ("amount", "=", line["amount"]), ("date", ">=", lo), ("date", "<=", hi)],
                         fields=["id", "payment_ref"])
        return [s["id"] for s in same if norm(s["payment_ref"]) == norm(line["payment_ref"])]

    def match_rule(self, ref):
        for r in self.cfg["rules"]:
            if re.search(r["pattern"], ref or "", re.I):
                return r
        return None

    def find_bill(self, line, partner_id):
        """Open bill/invoice that clearly matches: reference in the bank text,
        or the only open document of the partner close in GBP value and date."""
        out = line["amount"] < 0
        mtypes = ["in_invoice", "out_refund"] if out else ["out_invoice", "in_refund"]
        dom = [("state", "=", "posted"), ("move_type", "in", mtypes),
               ("payment_state", "in", ["not_paid", "partial"])]
        bills = self.od.x("account.move", "search_read", dom,
                          fields=["id", "name", "ref", "partner_id", "amount_residual_signed",
                                  "amount_residual", "currency_id", "invoice_date"])
        ref = (line["payment_ref"] or "").lower()
        by_ref = [b for b in bills if b["ref"] and len(b["ref"]) >= 5 and b["ref"].lower() in ref]
        if len(by_ref) == 1:
            return by_ref[0]
        if not partner_id:
            return None
        d = dt.date.fromisoformat(line["date"])
        cands = []
        for b in bills:
            if not b["partner_id"] or b["partner_id"][0] != partner_id or not b["invoice_date"]:
                continue
            bd = dt.date.fromisoformat(b["invoice_date"])
            if not (-self.tol["bill_days_before"] <= (d - bd).days <= self.tol["bill_days_after"]):
                continue
            same_cur = b["currency_id"][1] == line["currency"]
            if same_cur and abs(abs(b["amount_residual"]) - abs(line["amount"])) < 0.005:
                cands.append(b)
                continue
            gbp_res = abs(b["amount_residual_signed"])
            if gbp_res and abs(gbp_res - abs(line["gbp"])) / gbp_res <= self.tol["bill_match_pct"]:
                cands.append(b)
        return cands[0] if len(cands) == 1 else None

    def reconcile_bill(self, line, bill):
        if not self.apply:
            return "dry-run"
        partner = bill["partner_id"][0]
        payable = self.od.x("account.move.line", "search_read",
                            [("move_id", "=", bill["id"]),
                             ("account_id.account_type", "in", ["liability_payable", "asset_receivable"]),
                             ("reconciled", "=", False)], fields=["id", "account_id"])[0]
        self.book(line, payable["account_id"][0], partner)
        bl = self.od.x("account.move.line", "search_read",
                       [("move_id", "=", line["move_id"][0]), ("account_id", "=", payable["account_id"][0])],
                       fields=["id"])[0]["id"]
        self.od.x("account.move.line", "reconcile", [bl, payable["id"]])
        w = self.writeoff(payable["id"], partner, "Rounding residual " + (bill["ref"] or bill["name"]))
        st = self.od.x("account.move", "read", [bill["id"]], fields=["payment_state"])[0]["payment_state"]
        return st if w is not None else st + " (residual left, above write-off limit)"

    def precedent(self, line):
        """How the same payee was booked before: (account_id, partner_id) or None."""
        key = norm(line["payment_ref"])
        if not key:
            return None
        words = key.split()[:2]
        dom = [("is_reconciled", "=", True), ("id", "!=", line["id"])]
        for w in words:
            dom.append(("payment_ref", "ilike", w))
        prev = self.od.x("account.bank.statement.line", "search_read", dom,
                         fields=["payment_ref", "move_id", "amount"], order="date desc", limit=20)
        prev = [p for p in prev if norm(p["payment_ref"]) == key and (p["amount"] < 0) == (line["amount"] < 0)][:5]
        if not prev:
            return None
        skip = {self.acc["bank_suspense"], self.acc["parked_suspense"], self.acc["transfer"]}
        found = []
        for p in prev:
            amls = self.od.x("account.move.line", "search_read",
                             [("move_id", "=", p["move_id"][0]), ("account_id.account_type", "not in",
                                                                  ["asset_cash", "liability_credit_card"])],
                             fields=["account_id", "partner_id"])
            if not amls:
                continue
            a = amls[0]
            if a["account_id"][0] in skip:
                return None
            partner = a["partner_id"][0] if a["partner_id"] else None
            if a["account_id"][0] == self.acc["creditors"] and partner:
                exp = self.od.x("account.move.line", "search_read",
                                [("partner_id", "=", partner), ("move_id.move_type", "=", "in_invoice"),
                                 ("move_id.state", "=", "posted"), ("display_type", "=", "product")],
                                fields=["account_id"], order="date desc", limit=1)
                if not exp:
                    return None
                found.append((exp[0]["account_id"][0], partner))
            else:
                found.append((a["account_id"][0], partner))
        accounts = {f[0] for f in found}
        if len(accounts) != 1:
            return None
        return found[0]

    def transfers(self, lines):
        pats = self.cfg["transfer_patterns"]
        tr = [l for l in lines if any(re.search(p, l["payment_ref"] or "", re.I) for p in pats)]
        used = set()
        for a in tr:
            if a["id"] in used:
                continue
            best = None
            for b in tr:
                if b["id"] in used or b["id"] == a["id"] or b["journal_id"][0] == a["journal_id"][0]:
                    continue
                if (a["gbp"] < 0) == (b["gbp"] < 0):
                    continue
                days = abs((dt.date.fromisoformat(a["date"]) - dt.date.fromisoformat(b["date"])).days)
                diff = abs(abs(a["gbp"]) - abs(b["gbp"]))
                if days <= self.tol["transfer_days"] and diff <= abs(a["gbp"]) * self.tol["transfer_gbp_pct"]:
                    if best is None or diff < best[1]:
                        best = (b, diff)
            if best:
                b = best[0]
                used |= {a["id"], b["id"]}
                fx = None
                if self.apply:
                    ids = []
                    for s in (a, b):
                        sl = self.susp_line(s["move_id"][0])
                        self.book(s, self.acc["transfer"])
                        ids.append(sl["id"])
                    self.od.x("account.move.line", "reconcile", ids)
                    for i in ids:
                        r = self.writeoff(i, False, "Exchange difference internal transfer")
                        if r:
                            fx = r
                self.report["booked"].append(self.info(a, {"how": "transfer", "other_side": b["id"],
                                                           "other_journal": b["journal_id"][1],
                                                           "exchange_diff_gbp": fx}))
                self.report["booked"].append(self.info(b, {"how": "transfer", "other_side": a["id"]}))
        return tr, used

    def run(self):
        lines = self.load_lines()
        tr, used = self.transfers(lines)
        tr_ids = {l["id"] for l in tr}
        for l in lines:
            if l["id"] in used:
                continue
            if l["id"] in tr_ids:
                self.report["suspense"].append(self.info(l, {"why": "transfer, other side not found"}))
                continue
            dups = self.is_duplicate(l)
            if dups:
                self.report["suspense"].append(self.info(l, {"why": "possible duplicate", "same_as": dups}))
                self.report["unusual"].append(self.info(l, {"what": "possible duplicate", "same_as": dups}))
                continue
            if abs(l["gbp"]) >= self.tol["large_amount_gbp"]:
                self.report["unusual"].append(self.info(l, {"what": "large amount"}))
            if any(re.search(a["pattern"], l["payment_ref"] or "", re.I) for a in self.cfg.get("ask_patterns", [])):
                self.report["suspense"].append(self.info(l, {"why": "payee needs confirmation"}))
                continue
            rule = self.match_rule(l["payment_ref"])
            partner = (rule or {}).get("partner_id") or (l["partner_id"][0] if l["partner_id"] else None)
            bill = self.find_bill(l, partner)
            if bill:
                st = self.reconcile_bill(l, bill)
                self.report["booked"].append(self.info(l, {"how": "bill", "bill": bill["name"],
                                                           "ref": bill["ref"], "bill_state": st}))
                continue
            if rule:
                self.book(l, self.code_id(rule["account"]), rule.get("partner_id"))
                self.report["booked"].append(self.info(l, {"how": "rule", "account": rule["account"]}))
                continue
            prec = self.precedent(l)
            if prec:
                self.book(l, prec[0], prec[1])
                code = self.od.x("account.account", "read", [prec[0]], fields=["code"])[0]["code"]
                self.report["booked"].append(self.info(l, {"how": "precedent", "account": code}))
                continue
            self.report["suspense"].append(self.info(l, {"why": "new payee, no precedent"}))
        self.checks()
        return self.report

    def checks(self):
        def bal(acc):
            amls = self.od.x("account.move.line", "search_read",
                             [("account_id", "=", acc), ("parent_state", "=", "posted")], fields=["balance"])
            return round(sum(a["balance"] for a in amls), 2)

        open_lines = self.od.x("account.bank.statement.line", "search_read",
                               [("is_reconciled", "=", False)], fields=["move_id", "amount"])
        open_susp = round(sum(-(self.susp_line(o["move_id"][0]) or {"balance": 0})["balance"] for o in open_lines), 2)
        susp = bal(self.acc["bank_suspense"])
        transfer = bal(self.acc["transfer"])
        not_rec = []
        if self.apply:
            ids = [b["id"] for b in self.report["booked"]]
            if ids:
                rec = self.od.x("account.bank.statement.line", "read", ids, fields=["is_reconciled"])
                not_rec = [r["id"] for r in rec if not r["is_reconciled"]]
        drafts = self.od.x("account.move", "search_count",
                           [("state", "=", "draft"), ("move_type", "in", ["in_invoice", "in_refund"])])
        parked = bal(self.acc["parked_suspense"])
        self.report["checks"] = {
            "open_bank_lines": len(open_lines),
            "bank_suspense_balance": susp,
            "suspense_equals_open_lines": abs(susp + open_susp) < 0.01,
            "transfer_balance": transfer,
            "transfer_is_zero": abs(transfer) < 0.01,
            "booked_not_reconciled": not_rec,
            "draft_bills_waiting": drafts,
            "parked_suspense_120099": parked,
        }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="book; without it nothing is changed")
    args = ap.parse_args()
    rep = Run(args.apply).run()
    json.dump(rep, sys.stdout, indent=1, default=str)
    print()


if __name__ == "__main__":
    main()
