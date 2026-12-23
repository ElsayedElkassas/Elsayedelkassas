#!/usr/bin/env python3
"""Daily bank run for KJ ECOMMERCE LIMITED.

  ODOO_API_KEY=... python3 bookkeeping/kj_ecommerce_daily_run.py [--dry-run] [--json out.json]
  ODOO_API_KEY=... python3 bookkeeping/kj_ecommerce_daily_run.py --book <bank line id> <account code>
  ODOO_API_KEY=... python3 bookkeeping/kj_ecommerce_daily_run.py --learn "<regex>" <account code> [--direction in|out] [--name "Payee"]

What it does, in order, for every unreconciled bank line dated after the lock date:
  1. reconcile it with an open invoice or bill that clearly matches
  2. pair internal transfers / currency exchanges on the transfer account,
     reconcile both sides, and write any small rate difference to exchange gains/losses
  3. hold back possible double payments (compared with booked lines too)
  4. book known payees with the rules file, else the way Odoo booked the payee before
  5. leave everything else on the suspense account and report it
It never touches lines on or before the lock date and never changes reconciled entries.
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from odoo_books import (Odoo, account_ids, deadline_lines, is_transfer, load_rules,  # noqa: E402
                        lock_date, match_rule, save_rules)

HERE = os.path.dirname(os.path.abspath(__file__))
RULES = os.path.join(HERE, "kj_ecommerce_rules.json")


def money(a, cur):
    sym = {"GBP": "£", "EUR": "€", "USD": "$"}.get(cur, cur + " ")
    s = f"{abs(a):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return ("-" if a < 0 else "+") + sym + s


def d_nl(d):
    m = ["jan", "feb", "mrt", "apr", "mei", "jun", "jul", "aug", "sep", "okt", "nov", "dec"]
    y, mo, da = d.split("-")
    return f"{int(da)} {m[int(mo) - 1]}"


class Run:
    def __init__(self, odoo, cfg, dry):
        self.o, self.cfg, self.dry = odoo, cfg, dry
        a = cfg["accounts"]
        self.acc = account_ids(odoo, {a["suspense"], a["transfer"], a["fx"]}
                               | {r["account"] for r in cfg["rules"]})
        self.susp, self.transit, self.fx = self.acc[a["suspense"]], self.acc[a["transfer"]], self.acc[a["fx"]]
        self.lock = lock_date(odoo)
        self.journals = {j["id"]: j for j in odoo.call(
            "account.journal", "search_read", [("type", "=", "bank")],
            fields=["name", "currency_id"])}
        self.ccy = {jid: (j["currency_id"][1] if j["currency_id"] else "GBP") for jid, j in self.journals.items()}
        fxj = odoo.call("account.journal", "search", [("code", "=", a.get("fx_journal_code", "EXCH"))])
        self.fx_journal = fxj[0] if fxj else None
        self.booked, self.left, self.notes = [], [], []

    # ---------- reading ----------
    def open_lines(self):
        L = self.o.call("account.bank.statement.line", "search_read",
                        [("is_reconciled", "=", False), ("date", ">", self.lock),
                         ("journal_id", "in", list(self.journals))],
                        fields=["id", "date", "amount", "journal_id", "payment_ref", "partner_id",
                                "move_id", "foreign_currency_id", "amount_currency"], order="date,id")
        mids = [l["move_id"][0] for l in L]
        susp = defaultdict(list)
        for m in self.o.call("account.move.line", "search_read",
                             [("move_id", "in", mids), ("account_id", "=", self.susp)],
                             fields=["move_id", "balance"]):
            susp[m["move_id"][0]].append(m)
        for l in L:
            l["ccy"] = self.ccy[l["journal_id"][0]]
            l["susp"] = susp[l["move_id"][0]]
            l["gbp"] = -sum(m["balance"] for m in l["susp"])  # GBP value of the bank movement
            l["ref"] = l["payment_ref"] or ""
        return [l for l in L if len(l["susp"]) == 1]

    # ---------- writing ----------
    def set_account(self, line, account_id, partner_id=None, how=""):
        if line["date"] <= self.lock:
            return False
        if not self.dry:
            if partner_id and not line["partner_id"]:
                self.o.call("account.bank.statement.line", "write", [line["id"]], {"partner_id": partner_id})
            self.o.call("account.bank.statement.line", "set_account_bank_statement_line",
                        [line["id"]], line["susp"][0]["id"], account_id)
            # Odoo may replace the counterpart line, so read it again
            line["susp"] = self.o.call("account.move.line", "search_read",
                                       [("move_id", "=", line["move_id"][0]), ("account_id", "=", account_id)],
                                       fields=["move_id", "balance"])
        self.booked.append((line, how))
        return True

    def reconcile(self, ids):
        if self.dry:
            return
        try:
            self.o.call("account.move.line", "reconcile", ids)
        except RuntimeError as e:
            if "marshal" not in str(e):
                raise

    # ---------- 1. invoices and bills ----------
    def match_documents(self, lines):
        docs = self.o.call("account.move", "search_read",
                           [("move_type", "in", ["out_invoice", "in_invoice", "out_refund", "in_refund"]),
                            ("state", "=", "posted"), ("payment_state", "in", ["not_paid", "partial"])],
                           fields=["name", "ref", "partner_id", "amount_residual", "currency_id", "move_type"])
        rest = []
        used = set()
        for l in lines:
            hit = None
            for d in docs:
                if d["id"] in used or d["currency_id"][1] != l["ccy"]:
                    continue
                sign = 1 if d["move_type"] in ("out_invoice", "in_refund") else -1
                if round(sign * d["amount_residual"] - l["amount"], 2) != 0:
                    continue
                same_partner = l["partner_id"] and d["partner_id"] and l["partner_id"][0] == d["partner_id"][0]
                ref_hit = any(t and len(t) >= 4 and t.lower() in l["ref"].lower() for t in (d["name"], d["ref"]))
                if same_partner or ref_hit:
                    hit = d
                    break
            if not hit:
                rest.append(l)
                continue
            used.add(hit["id"])
            open_ml = self.o.call("account.move.line", "search_read",
                                  [("move_id", "=", hit["id"]), ("reconciled", "=", False),
                                   ("account_id.account_type", "in", ["asset_receivable", "liability_payable"])],
                                  fields=["id", "account_id", "partner_id"])
            if len(open_ml) != 1:
                rest.append(l)
                continue
            ml = open_ml[0]
            if self.set_account(l, ml["account_id"][0], ml["partner_id"] and ml["partner_id"][0], f"factuur {hit['name']}"):
                self.reconcile([l["susp"][0]["id"], ml["id"]])
        return rest

    # ---------- 2. internal transfers and exchanges ----------
    def transfers(self, lines):
        win = self.cfg.get("transfer_window_days", 3)
        tol = self.cfg.get("transfer_tolerance_gbp", 0.05)
        cand = [l for l in lines if is_transfer(self.cfg, l["ref"])]
        others = [l for l in lines if l not in cand]
        outs = [l for l in cand if l["amount"] < 0]
        ins = [l for l in cand if l["amount"] > 0]
        paired, done = [], set()
        near = lambda a, b: abs((dt.date.fromisoformat(a["date"]) - dt.date.fromisoformat(b["date"])).days) <= win
        for i in ins:
            for o_ in sorted(outs, key=lambda o: abs(o["gbp"] + i["gbp"])):
                if o_["id"] in done or o_["journal_id"][0] == i["journal_id"][0] or not near(i, o_):
                    continue
                if i["foreign_currency_id"] and i["foreign_currency_id"][1] == o_["ccy"]:
                    ok = abs(abs(i["amount_currency"]) - abs(o_["amount"])) <= tol
                elif i["ccy"] == o_["ccy"]:
                    ok = round(i["amount"] + o_["amount"], 2) == 0
                else:  # exchange: match on GBP value, allowing for the rate difference
                    ok = abs(i["gbp"] + o_["gbp"]) <= max(tol, abs(i["gbp"]) * self.cfg.get("fx_tolerance_pct", 2) / 100)
                if ok:
                    paired.append((o_, i))
                    done |= {o_["id"], i["id"]}
                    break
        for o_, i in paired:
            self.set_account(o_, self.transit, how="interne overboeking")
            self.set_account(i, self.transit, how="interne overboeking")
            # exact GBP counter value: if one side is GBP, value the foreign side at that GBP amount
            if not self.dry:
                self.exact_gbp(o_, i)
            diff = round(o_["gbp"] + i["gbp"], 2)  # o_.gbp negative, i.gbp positive
            if self.dry:
                if diff:
                    self.notes.append(f"Koersverschil interne wissel {d_nl(i['date'])}: {money(diff, 'GBP')} naar exchange gains/losses")
                continue
            ids = [o_["susp"][0]["id"], i["susp"][0]["id"]]
            self.reconcile(ids)
            # Odoo books its own rate difference when both sides carry the same foreign
            # currency. Only what is still open after reconciling goes to exchange gains/losses.
            left = round(sum(m["amount_residual"] for m in self.o.call(
                "account.move.line", "read", ids, fields=["amount_residual"])), 2)
            if left and self.fx_journal:
                later = max(o_["date"], i["date"])
                mv = self.o.call("account.move", "create", {
                    "journal_id": self.fx_journal, "date": later,
                    "ref": f"Koersverschil {o_['ref']} {later}",
                    "line_ids": [
                        (0, 0, {"account_id": self.transit, "name": "Koersverschil interne wissel",
                                "debit": -left if left < 0 else 0, "credit": left if left > 0 else 0}),
                        (0, 0, {"account_id": self.fx, "name": "Koersverschil interne wissel",
                                "debit": left if left > 0 else 0, "credit": -left if left < 0 else 0})]})
                self.o.call("account.move", "action_post", [mv])
                ids += self.o.call("account.move.line", "search", [("move_id", "=", mv), ("account_id", "=", self.transit)])
                self.reconcile(ids)
            if diff:
                self.notes.append(f"Koersverschil interne wissel {d_nl(max(o_['date'], i['date']))}: {money(diff, 'GBP')} naar exchange gains/losses")
        unpaired = [l for l in cand if l["id"] not in done]
        for l in unpaired:
            self.left.append((l, "overboeking zonder tegenkant"))
        return others

    def exact_gbp(self, o_, i):
        gbp_side = o_ if o_["ccy"] == "GBP" else i if i["ccy"] == "GBP" else None
        if not gbp_side:
            return
        fx_side = i if gbp_side is o_ else o_
        target = round(abs(gbp_side["amount"]), 2)
        if round(abs(fx_side["gbp"]) - target, 2) == 0:
            return
        sign = 1 if fx_side["amount"] > 0 else -1
        mls = self.o.call("account.move.line", "search_read", [("move_id", "=", fx_side["move_id"][0])],
                          fields=["id", "account_id", "balance"])
        if len(mls) != 2:
            return
        try:
            self.o.call("account.move", "write", [fx_side["move_id"][0]], {"line_ids": [
                (1, m["id"], {"balance": sign * target if m["account_id"][0] != self.transit else -sign * target})
                for m in mls]})
        except RuntimeError as e:
            return  # Odoo locks the amounts of posted bank entries; the difference goes to exchange gains/losses
        fx_side["gbp"] = sign * target

    # ---------- 3. duplicates + rules + history ----------
    def rules(self, lines):
        if not lines:
            return
        win = self.cfg.get("duplicate_window_days", 1)
        first = dt.date.fromisoformat(lines[0]["date"]) - dt.timedelta(days=win)
        recent = self.o.call("account.bank.statement.line", "search_read",
                             [("date", ">=", first.isoformat()), ("amount", "<", 0)],
                             fields=["date", "amount", "journal_id", "payment_ref"], order="date,id")
        for l in lines:
            dup = next((s for s in recent if s["id"] < l["id"] and s["amount"] == l["amount"]
                        and s["journal_id"][0] == l["journal_id"][0] and (s["payment_ref"] or "") == l["ref"]
                        and abs((dt.date.fromisoformat(s["date"]) - dt.date.fromisoformat(l["date"])).days) <= win), None)
            if dup:
                self.left.append((l, f"mogelijk dubbel met {d_nl(dup['date'])}"))
                continue
            r = match_rule(self.cfg, l["ref"], l["amount"])
            if r:
                self.set_account(l, self.acc[r["account"]], r.get("partner_id"), f"{r['account']} ({r['name']})")
                continue
            h = self.history(l)
            if h:
                self.set_account(l, h[0], how=f"{h[1]} (zoals eerder)")
            else:
                self.left.append((l, "onbekend"))

    def history(self, line):
        """Account used for the same payee and direction before, or None if there is no clear precedent."""
        key = re.split(r"\s+(?:-|\|)\s+|\s*\*|\d{3,}", line["ref"])[0].strip()
        if len(key) < 4 or key.lower().startswith(("payment", "refund", "transfer", "to ")) and len(key.split()) < 3:
            return None
        old = self.o.call("account.bank.statement.line", "search_read",
                          [("is_reconciled", "=", True), ("payment_ref", "=ilike", key.replace("%", "") + "%"),
                           ("amount", ">" if line["amount"] > 0 else "<", 0)],
                          fields=["move_id"], order="date desc,id desc", limit=3)
        found = set()
        for st in old:
            mls = self.o.call("account.move.line", "search_read",
                              [("move_id", "=", st["move_id"][0]), ("account_id.account_type", "!=", "asset_cash")],
                              fields=["account_id", "partner_id"])
            if len(mls) != 1:
                return None
            acc = mls[0]["account_id"]
            if acc[0] in (self.transit, self.susp, self.fx):
                return None
            if acc[1].startswith("210000"):  # paid through a bill: use the expense account on that supplier's bill
                bill = mls[0]["partner_id"] and self.o.call(
                    "account.move.line", "search_read",
                    [("partner_id", "=", mls[0]["partner_id"][0]), ("move_id.move_type", "=", "in_invoice"),
                     ("parent_state", "=", "posted"), ("display_type", "=", "product")],
                    fields=["account_id"], order="date desc", limit=1)
                if not bill:
                    return None
                acc = bill[0]["account_id"]
            found.add(tuple(acc))
        return found.pop() if len(found) == 1 else None

    # ---------- checks ----------
    def checks(self):
        if self.dry:
            return []
        issues = []
        ids = [l["id"] for l, _ in self.booked]
        if ids:
            not_rec = [r["id"] for r in self.o.call("account.bank.statement.line", "read", ids, fields=["is_reconciled"])
                       if not r["is_reconciled"]]
            if not_rec:
                issues.append(f"{len(not_rec)} geboekte regels niet afgeletterd: {not_rec}")
        total = sum(m["balance"] for m in self.o.call("account.move.line", "search_read",
                    [("account_id", "=", self.susp), ("parent_state", "=", "posted")], fields=["balance"]))
        open_ = self.o.call("account.bank.statement.line", "search_read",
                            [("is_reconciled", "=", False), ("journal_id", "in", list(self.journals))], fields=["move_id"])
        on_open = sum(m["balance"] for m in self.o.call("account.move.line", "search_read",
                      [("move_id", "in", [x["move_id"][0] for x in open_]), ("account_id", "=", self.susp)], fields=["balance"]))
        if round(total - on_open, 2):
            issues.append(f"Suspense {money(total, 'GBP')} sluit niet aan op open regels {money(on_open, 'GBP')}")
        transit = sum(m["amount_residual"] for m in self.o.call("account.move.line", "search_read",
                      [("account_id", "=", self.transit), ("reconciled", "=", False), ("parent_state", "=", "posted"),
                       ("date", ">", self.lock)], fields=["amount_residual"]))
        if round(transit, 2):
            issues.append(f"Funds in Transit staat niet op nul: {money(transit, 'GBP')}")
        return issues

    # ---------- report ----------
    def report(self, issues):
        out = []
        if not self.booked and not self.left and not issues:
            out.append("Niets nieuws vandaag. Alle bankregels zijn bijgewerkt.")
        else:
            if self.booked:
                out.append(f"Vandaag geboekt: {len(self.booked)} regels.")
                grp = defaultdict(lambda: [0, 0.0])
                for l, how in self.booked:
                    grp[how][0] += 1
                    grp[how][1] += l["gbp"]
                for how, (n, g) in sorted(grp.items(), key=lambda t: -abs(t[1][1])):
                    out.append(f"- {how}: {n}x, {money(g, 'GBP')}")
            else:
                out.append("Vandaag niets geboekt.")
            if self.left:
                out.append("")
                out.append(f"Op suspense: {len(self.left)} regels.")
                for l, why in self.left:
                    fx = f" ({money(l['gbp'], 'GBP')})" if l["ccy"] != "GBP" else ""
                    out.append(f"- {d_nl(l['date'])} {l['ref'][:60]}: {money(l['amount'], l['ccy'])}{fx}. {why.capitalize()}.")
            big = [l for l, _ in self.booked + self.left if abs(l["gbp"]) >= 5000]
            if big or self.notes or issues:
                out.append("")
                out.append("Let op:")
                for l in big:
                    out.append(f"- Groot bedrag: {l['ref'][:50]} {money(l['amount'], l['ccy'])} op {d_nl(l['date'])}.")
                out += [f"- {n}." for n in self.notes]
                out += [f"- {i}." for i in issues]
        out.append("")
        out += deadline_lines(self.cfg)
        return "\n".join(out)


def learn(cfg, pattern, account, direction, name):
    re.compile(pattern)
    cfg["rules"] = [r for r in cfg["rules"] if r["pattern"] != pattern]
    rule = {"name": name or pattern, "pattern": pattern, "account": account}
    if direction:
        rule["direction"] = direction
    cfg["rules"].append(rule)
    save_rules(RULES, cfg)
    print(f"Regel toegevoegd: {rule}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json")
    ap.add_argument("--learn", nargs=2, metavar=("PATTERN", "ACCOUNT"))
    ap.add_argument("--book", nargs=2, metavar=("LINE_ID", "ACCOUNT"))
    ap.add_argument("--direction", choices=["in", "out"])
    ap.add_argument("--name")
    a = ap.parse_args()
    cfg = load_rules(RULES)
    if a.learn:
        learn(cfg, a.learn[0], a.learn[1], a.direction, a.name)
    odoo = Odoo(cfg)
    run = Run(odoo, cfg, a.dry_run)
    lines = run.open_lines()
    if a.book:
        line = next((l for l in lines if l["id"] == int(a.book[0])), None)
        if not line:
            raise SystemExit("Bank line not found, already booked or locked.")
        run.set_account(line, account_ids(odoo, [a.book[1]])[a.book[1]], how=a.book[1])
        print(run.report(run.checks()))
        return
    lines = run.match_documents(lines)
    lines = run.transfers(lines)
    run.rules(lines)
    issues = run.checks()
    print(run.report(issues))
    if a.json:
        with open(a.json, "w") as f:
            json.dump({"booked": [(l["id"], h) for l, h in run.booked],
                       "left": [(l["id"], w) for l, w in run.left], "issues": issues}, f, indent=1)


if __name__ == "__main__":
    main()
