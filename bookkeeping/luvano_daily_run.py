#!/usr/bin/env python3
"""Daily bank bookkeeping run for LUVANO LTD (Odoo).

Credentials come from the environment, never from this repo:
    ODOO_USERNAME, ODOO_API_KEY   (ODOO_URL / ODOO_DB override the rules file)

Usage:
    python3 bookkeeping/luvano_daily_run.py                 # dry run: show what would be booked
    python3 bookkeeping/luvano_daily_run.py --apply         # book it
    python3 bookkeeping/luvano_daily_run.py --book LINE_ID ACCOUNT_CODE \
            [--rule "match text" --direction out --label "What it is"]
    python3 bookkeeping/luvano_daily_run.py --book-transfer LINE_ID LINE_ID
    python3 bookkeeping/luvano_daily_run.py --check         # only run the checks
    python3 bookkeeping/luvano_daily_run.py --deadlines

Never touches lines on or before the lock date and never edits existing bookings.
Output is JSON on stdout so the report can be written from it.
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
import xmlrpc.client
from pathlib import Path

HERE = Path(__file__).resolve().parent
RULES_PATH = HERE / "luvano_rules.json"


# --------------------------------------------------------------------------- odoo
class Odoo:
    def __init__(self, cfg):
        self.url = os.environ.get("ODOO_URL", cfg["odoo_url"]).rstrip("/")
        self.db = os.environ.get("ODOO_DB", cfg["odoo_db"])
        user = os.environ.get("ODOO_USERNAME")
        self.key = os.environ.get("ODOO_API_KEY")
        if not user or not self.key:
            sys.exit("Set ODOO_USERNAME and ODOO_API_KEY in the environment.")
        common = xmlrpc.client.ServerProxy(f"{self.url}/xmlrpc/2/common", allow_none=True)
        self.uid = common.authenticate(self.db, user, self.key, {})
        if not self.uid:
            sys.exit("Odoo authentication failed.")
        self.m = xmlrpc.client.ServerProxy(f"{self.url}/xmlrpc/2/object", allow_none=True)

    def __call__(self, model, method, *args, **kw):
        return self.m.execute_kw(self.db, self.uid, self.key, model, method, list(args), kw)


def load_rules():
    return json.loads(RULES_PATH.read_text())


def save_rules(cfg):
    RULES_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")


# --------------------------------------------------------------------------- helpers
def norm(text):
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def payee_key(text):
    t = re.sub(r"\(.*?\)", " ", text or "").upper()
    t = re.sub(r"[^A-Z ]", " ", t)
    words = [w for w in t.split() if len(w) >= 2 and w not in {"TRANSFER", "PAYMENT", "FEE", "COLLECTION"}]
    return " ".join(words[:3])


def d(s):
    return dt.date.fromisoformat(s)


class Ctx:
    def __init__(self, odoo, cfg):
        self.o, self.cfg = odoo, cfg
        comp = odoo("res.company", "search_read", [], fields=["name", "currency_id", "fiscalyear_lock_date", "hard_lock_date"], limit=1)[0]
        self.company = comp
        locks = [x for x in (comp.get("fiscalyear_lock_date"), comp.get("hard_lock_date")) if x]
        self.lock = max(locks) if locks else "1900-01-01"
        codes = dict(cfg["accounts"])
        wanted = {codes["suspense"], codes["transfer"], codes["fx"]}
        wanted |= {r["account"] for r in cfg["rules"]}
        accs = odoo("account.account", "search_read", [["code", "in", sorted(wanted)]], fields=["code", "name"])
        self.acc = {a["code"]: a for a in accs}
        self.suspense = self.acc[codes["suspense"]]["id"]
        self.transfer = self.acc[codes["transfer"]]["id"]
        self.fx = self.acc[codes["fx"]]["id"]
        self.misc_journal = odoo("account.journal", "search", [["code", "=", cfg["fx_journal_code"]]], limit=1)[0]
        self.journals = {j["id"]: j for j in odoo("account.journal", "search_read", [["type", "in", ["bank", "cash", "credit"]]],
                                                    fields=["name", "currency_id", "default_account_id"])}

    def acc_id(self, code):
        if code not in self.acc:
            a = self.o("account.account", "search_read", [["code", "=", code]], fields=["code", "name"])
            if not a:
                raise ValueError(f"Account {code} not found")
            self.acc[code] = a[0]
        return self.acc[code]["id"]


def open_lines(ctx, after_lock=True):
    dom = [["is_reconciled", "=", False]]
    if after_lock:
        dom.append(["date", ">", ctx.lock])
    sts = ctx.o("account.bank.statement.line", "search_read", dom,
                fields=["date", "journal_id", "payment_ref", "partner_id", "partner_name", "amount", "currency_id",
                        "foreign_currency_id", "amount_currency", "move_id"], order="date,id")
    if not sts:
        return []
    amls = ctx.o("account.move.line", "search_read", [["move_id", "in", [s["move_id"][0] for s in sts]]],
                 fields=["move_id", "account_id", "balance", "amount_currency"])
    by_move = {}
    for l in amls:
        by_move.setdefault(l["move_id"][0], []).append(l)
    for s in sts:
        lines = by_move.get(s["move_id"][0], [])
        bank_acc = ctx.journals[s["journal_id"][0]]["default_account_id"][0]
        s["gbp"] = round(sum(l["balance"] for l in lines if l["account_id"][0] == bank_acc), 2)
        s["suspense_aml_ids"] = [l["id"] for l in lines if l["account_id"][0] == ctx.suspense]
        s["text"] = norm(" ".join(filter(None, [s["payment_ref"], (s["partner_id"] or [0, ""])[1], s.get("partner_name") or ""])))
        s["direction"] = "in" if s["amount"] > 0 else "out"
        s["cur"] = s["currency_id"][1]
    return sts


def short(s):
    return {"id": s["id"], "date": s["date"], "bank": s["journal_id"][1], "payee": (s["payment_ref"] or "")[:90],
            "amount": s["amount"], "currency": s["cur"], "gbp": s["gbp"]}


# --------------------------------------------------------------------------- matching
def find_duplicates(ctx, lines):
    """Same bank, amount, payee key, within 1 day: either among open lines or already booked."""
    dups = {}
    for i, a in enumerate(lines):
        for b in lines[i + 1:]:
            if (a["journal_id"][0] == b["journal_id"][0] and a["amount"] == b["amount"]
                    and payee_key(a["payment_ref"]) == payee_key(b["payment_ref"])
                    and abs((d(a["date"]) - d(b["date"])).days) <= 1):
                dups[b["id"]] = f"zelfde als open lijn {a['id']}"
    for a in lines:
        if a["id"] in dups:
            continue
        lo = (d(a["date"]) - dt.timedelta(days=1)).isoformat()
        hi = (d(a["date"]) + dt.timedelta(days=1)).isoformat()
        prev = ctx.o("account.bank.statement.line", "search_read",
                     [["id", "!=", a["id"]], ["journal_id", "=", a["journal_id"][0]], ["amount", "=", a["amount"]], ["is_reconciled", "=", True],
                      ["date", ">=", lo], ["date", "<=", hi]], fields=["payment_ref", "date"])
        for p in prev:
            if payee_key(p["payment_ref"]) == payee_key(a["payment_ref"]):
                dups[a["id"]] = f"zelfde als geboekte lijn {p['id']} ({p['date']})"
                break
    return dups


def match_bill(ctx, s):
    """Open bill/invoice with the same amount in the same currency and the partner or reference in the bank text."""
    acc_type = "liability_payable" if s["amount"] < 0 else "asset_receivable"
    cands = ctx.o("account.move.line", "search_read",
                  [["account_id.account_type", "=", acc_type], ["reconciled", "=", False], ["parent_state", "=", "posted"],
                   ["currency_id", "=", s["currency_id"][0]], ["amount_residual_currency", "=", s["amount"]],
                   ["move_id.move_type", "in", ["in_invoice", "in_refund", "out_invoice", "out_refund"]]],
                  fields=["move_id", "partner_id", "amount_residual_currency", "ref", "name"])
    good = []
    for c in cands:
        partner = norm((c["partner_id"] or [0, ""])[1])
        refs = [norm(c.get("ref") or ""), norm(c["move_id"][1].split(" (")[0])]
        same_partner = s["partner_id"] and c["partner_id"] and s["partner_id"][0] == c["partner_id"][0]
        partner_in_text = partner and (partner in s["text"] or payee_key(partner) and payee_key(partner).lower() in s["text"])
        ref_in_text = any(r and len(r) >= 4 and r in s["text"] for r in refs)
        if same_partner or partner_in_text or ref_in_text:
            good.append(c)
    return good[0] if len(good) == 1 else None


def is_transfer(ctx, s):
    return any(p in s["text"] for p in ctx.cfg["transfer_patterns"])


def pair_transfers(ctx, lines):
    outs = [s for s in lines if is_transfer(ctx, s) and s["amount"] < 0]
    ins = [s for s in lines if is_transfer(ctx, s) and s["amount"] > 0]
    pairs, used = [], set()
    gap, pct = ctx.cfg["transfer_max_gap_days"], ctx.cfg["transfer_max_gbp_diff_pct"]
    for o in outs:
        best = None
        for i in ins:
            if i["id"] in used or i["journal_id"][0] == o["journal_id"][0]:
                continue
            if abs((d(i["date"]) - d(o["date"])).days) > gap:
                continue
            diff = abs(i["gbp"] + o["gbp"])
            if diff <= abs(o["gbp"]) * pct / 100 and (best is None or diff < best[0]):
                best = (diff, i)
        if best:
            used.add(best[1]["id"])
            used.add(o["id"])
            pairs.append((o, best[1]))
    return pairs, used


def rule_for(ctx, s):
    for r in ctx.cfg["rules"]:
        if r["match"].lower() in s["text"] and r["direction"] in (s["direction"], "any"):
            return r
    return None


# --------------------------------------------------------------------------- booking
def set_account(ctx, s, account_id):
    try:
        ctx.o("account.bank.statement.line", "set_account_bank_statement_line", [s["id"]], s["suspense_aml_ids"], account_id)
    except xmlrpc.client.Fault:
        # fallback: reset the statement move to draft, change the suspense line, post again
        move = s["move_id"][0]
        ctx.o("account.move", "button_draft", [move])
        ctx.o("account.move.line", "write", s["suspense_aml_ids"], {"account_id": account_id})
        ctx.o("account.move", "action_post", [move])


def reconcile_with(ctx, s, aml_id):
    ctx.o("account.bank.statement.line", "set_line_bank_statement_line", [s["id"]], [aml_id])


def book_transfer(ctx, a, b):
    set_account(ctx, a, ctx.transfer)
    set_account(ctx, b, ctx.transfer)
    tl = ctx.o("account.move.line", "search_read",
               [["move_id", "in", [a["move_id"][0], b["move_id"][0]]], ["account_id", "=", ctx.transfer]],
               fields=["balance"])
    diff = round(sum(l["balance"] for l in tl), 2)
    ids = [l["id"] for l in tl]
    fx_move = None
    if abs(diff) >= 0.01:
        date = max(a["date"], b["date"])
        fx_move = ctx.o("account.move", "create", {
            "journal_id": ctx.misc_journal, "date": date, "ref": f"FX difference transfer {a['id']}/{b['id']}",
            "line_ids": [
                [0, 0, {"account_id": ctx.transfer, "name": "Transfer FX difference", "debit": max(-diff, 0), "credit": max(diff, 0)}],
                [0, 0, {"account_id": ctx.fx, "name": "Transfer FX difference", "debit": max(diff, 0), "credit": max(-diff, 0)}],
            ]})
        ctx.o("account.move", "action_post", [fx_move])
        ids += ctx.o("account.move.line", "search", [["move_id", "=", fx_move], ["account_id", "=", ctx.transfer]])
    ctx.o("account.move.line", "reconcile", ids)
    return diff, fx_move


# --------------------------------------------------------------------------- checks
def checks(ctx):
    tr = ctx.o("account.move.line", "search_read", [["account_id", "=", ctx.transfer], ["parent_state", "=", "posted"]], fields=["balance"])
    su = ctx.o("account.move.line", "search_read", [["account_id", "=", ctx.suspense], ["parent_state", "=", "posted"]], fields=["balance"])
    all_open = open_lines(ctx, after_lock=False)
    open_susp = -round(sum(s["gbp"] for s in all_open), 2)
    tr_bal, su_bal = round(sum(l["balance"] for l in tr), 2), round(sum(l["balance"] for l in su), 2)
    return {"transfer_balance": tr_bal, "transfer_ok": abs(tr_bal) < 0.05,
            "suspense_balance": su_bal, "open_lines_total": open_susp, "suspense_ok": abs(su_bal - open_susp) < 0.05,
            "open_lines_count": len(all_open),
            "open_on_or_before_lock": [short(s) for s in all_open if s["date"] <= ctx.lock]}


# --------------------------------------------------------------------------- deadlines
def add_years(day, n):
    try:
        return day.replace(year=day.year + n)
    except ValueError:  # 29 Feb
        return day.replace(year=day.year + n, day=28)


def deadlines(cfg, today=None):
    today = today or dt.date.today()
    inc = d(cfg["incorporation_date"])
    # Confirmation statement: made up to the day before each anniversary (Companies House), due 14 days later.
    cs = None
    for n in range(1, 50):
        due = add_years(inc, n) - dt.timedelta(days=1) + dt.timedelta(days=14)
        if due >= today:
            cs = due
            break
    # CT600: periods never longer than 12 months, filed 12 months after each period end.
    acc_end = d(cfg["first_accounts_end"])
    ends, start = [], inc
    for _ in range(50):
        end = min(add_years(start, 1) - dt.timedelta(days=1), acc_end)
        ends.append(end)
        start = end + dt.timedelta(days=1)
        if end == acc_end:
            acc_end = add_years(acc_end, 1)
    ct = next(add_years(e, 1) for e in ends if add_years(e, 1) >= today)
    return {"confirmation_statement": cs.isoformat(), "cs_days": (cs - today).days,
            "ct600": ct.isoformat(), "ct_days": (ct - today).days}


# --------------------------------------------------------------------------- main run
def run(ctx, apply):
    lines = open_lines(ctx)
    out = {"lock_date": ctx.lock, "open_after_lock": len(lines), "booked": [], "suspense": [], "unusual": [], "errors": []}
    dups = find_duplicates(ctx, lines)
    for s in lines:
        r = rule_for(ctx, s)
        if r and r.get("allow_repeats"):
            dups.pop(s["id"], None)
    pairs, in_pair = pair_transfers(ctx, lines)
    large = ctx.cfg["large_amount_gbp"]

    for s in lines:
        if abs(s["gbp"]) >= large and not is_transfer(ctx, s):
            out["unusual"].append({**short(s), "why": f"groot bedrag (>= GBP {large})"})
        if s["id"] in dups:
            out["suspense"].append({**short(s), "why": "mogelijk dubbel: " + dups[s["id"]]})
            out["unusual"].append({**short(s), "why": "mogelijk dubbel: " + dups[s["id"]]})

    for a, b in pairs:
        if a["id"] in dups or b["id"] in dups:
            continue
        entry = {"type": "transfer", "out": short(a), "in": short(b), "fx_diff_gbp": round(a["gbp"] + b["gbp"], 2)}
        if apply:
            try:
                diff, fx_move = book_transfer(ctx, a, b)
                entry["fx_diff_gbp"], entry["fx_move"] = diff, fx_move
            except Exception as e:  # leave on suspense, report
                out["errors"].append({"lines": [a["id"], b["id"]], "error": str(e)[-300:]})
                continue
        out["booked"].append(entry)

    for s in lines:
        if s["id"] in dups or s["id"] in in_pair:
            continue
        if is_transfer(ctx, s):
            out["suspense"].append({**short(s), "why": "transfer, andere kant ontbreekt"})
            continue
        bill = match_bill(ctx, s)
        if bill:
            entry = {"type": "bill", **short(s), "matched": bill["move_id"][1]}
            if apply:
                try:
                    reconcile_with(ctx, s, bill["id"])
                except Exception as e:
                    out["errors"].append({"line": s["id"], "error": str(e)[-300:]})
                    continue
            out["booked"].append(entry)
            continue
        r = rule_for(ctx, s)
        if r:
            entry = {"type": "rule", **short(s), "account": r["account"], "label": r["label"]}
            if apply:
                try:
                    set_account(ctx, s, ctx.acc_id(r["account"]))
                except Exception as e:
                    out["errors"].append({"line": s["id"], "error": str(e)[-300:]})
                    continue
            out["booked"].append(entry)
            continue
        out["suspense"].append({**short(s), "why": "nieuwe payee, geen precedent"})

    if apply:
        booked_ids = []
        for b in out["booked"]:
            booked_ids += [b["out"]["id"], b["in"]["id"]] if b["type"] == "transfer" else [b["id"]]
        if booked_ids:
            st = ctx.o("account.bank.statement.line", "read", booked_ids, fields=["is_reconciled"])
            out["not_reconciled_after_booking"] = [x["id"] for x in st if not x["is_reconciled"]]
        out["checks"] = checks(ctx)
    out["deadlines"] = deadlines(ctx.cfg)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--deadlines", action="store_true")
    ap.add_argument("--book", nargs=2, metavar=("LINE_ID", "ACCOUNT_CODE"))
    ap.add_argument("--book-transfer", nargs=2, type=int, metavar=("LINE_ID", "LINE_ID"))
    ap.add_argument("--rule", help="text to match next time (adds a payee rule)")
    ap.add_argument("--direction", default="out", choices=["in", "out", "any"])
    ap.add_argument("--label", default="")
    a = ap.parse_args()
    cfg = load_rules()
    if a.deadlines:
        print(json.dumps(deadlines(cfg), indent=2))
        return
    ctx = Ctx(Odoo(cfg), cfg)
    if a.check:
        print(json.dumps(checks(ctx), indent=2, ensure_ascii=False))
        return
    if a.book or a.book_transfer:
        ids = [int(a.book[0])] if a.book else list(a.book_transfer)
        lines = {s["id"]: s for s in open_lines(ctx) if s["id"] in ids}
        missing = [i for i in ids if i not in lines]
        if missing:
            sys.exit(f"Not open after the lock date: {missing}")
        if a.book:
            set_account(ctx, lines[ids[0]], ctx.acc_id(a.book[1]))
            if a.rule:
                cfg["rules"].insert(0, {"match": a.rule.lower(), "direction": a.direction, "account": a.book[1],
                                        "label": a.label or a.rule, "precedent": 1,
                                        "added": dt.date.today().isoformat()})
                save_rules(cfg)
            res = {"booked": ids[0], "account": a.book[1], "rule_added": bool(a.rule)}
        else:
            diff, fx = book_transfer(ctx, lines[ids[0]], lines[ids[1]])
            res = {"transfer": ids, "fx_diff_gbp": diff, "fx_move": fx}
        res["checks"] = checks(ctx)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return
    print(json.dumps(run(ctx, a.apply), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
