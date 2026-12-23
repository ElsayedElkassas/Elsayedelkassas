#!/usr/bin/env python3
"""Daily bank bookkeeping run for one Odoo client.

Books open bank lines from the payee rules, reconciles matching open bills,
pairs internal transfers on the transfer account, and prints a JSON report.

Credentials are never stored in this repository. They are read from the
config file named in the rules file (default ~/.config/suits/<client>.json):
    {"url": "...", "db": "...", "user": "...", "uid": 20, "api_key": "..."}

Usage:
    python3 seravision_daily_run.py            # book and report
    python3 seravision_daily_run.py --dry-run  # report only, change nothing
"""
import argparse
import datetime as dt
import json
import os
import re
import ssl
import sys
import urllib.request
import xmlrpc.client

HERE = os.path.dirname(os.path.abspath(__file__))
RULES_FILE = os.path.join(HERE, "seravision_rules.json")


def load_json(path):
    with open(os.path.expanduser(path)) as f:
        return json.load(f)


class Odoo:
    def __init__(self, cfg):
        ctx = ssl.create_default_context()
        ca = "/root/.ccr/ca-bundle.crt"
        if os.path.exists(ca):
            ctx = ssl.create_default_context(cafile=ca)
        self.db, self.key = cfg["db"], cfg["api_key"]
        url = cfg["url"].rstrip("/")
        self.uid = cfg.get("uid") or xmlrpc.client.ServerProxy(
            f"{url}/xmlrpc/2/common", context=ctx).authenticate(self.db, cfg["user"], self.key, {})
        self.m = xmlrpc.client.ServerProxy(f"{url}/xmlrpc/2/object", context=ctx, allow_none=True)

    def __call__(self, model, method, *args, **kw):
        return self.m.execute_kw(self.db, self.uid, self.key, model, method, list(args), kw)

    def reconcile(self, line_ids):
        # Odoo returns None here, which XML-RPC cannot marshal: ignore that fault only.
        try:
            self("account.move.line", "reconcile", line_ids)
        except xmlrpc.client.Fault as e:
            if "marshal None" not in str(e):
                raise


def compile_rules(cfg_rules, private):
    rules = cfg_rules["rules"] + private.get("rules", [])
    return [(re.compile(r["pattern"], re.I), r) for r in rules]


def match_rule(rules, ref):
    for rx, r in rules:
        if rx.search(ref):
            return r
    return None


def deadlines(R, today):
    """Next confirmation statement and CT600 dates that have not passed."""
    inc = dt.date.fromisoformat(R["incorporation_date"])
    first_ye = dt.date.fromisoformat(R["first_year_end"])
    mm, dd = map(int, R["year_end"].split("-"))

    def add_years(d, n):
        try:
            return d.replace(year=d.year + n)
        except ValueError:
            return d.replace(year=d.year + n, day=28)

    # Confirmation statement: statement date is the day before each anniversary, due 14 days later.
    cs = None
    for n in range(1, 60):
        due = add_years(inc, n) - dt.timedelta(days=1) + dt.timedelta(days=14)
        if due >= today:
            cs = due
            break
    # Companies House knows if the last one is still overdue: prefer its date when it is.
    ch_overdue = None
    try:
        req = urllib.request.Request(
            f"https://find-and-update.company-information.service.gov.uk/company/{R['companies_house_number']}",
            headers={"User-Agent": "Mozilla/5.0"})
        html = urllib.request.urlopen(req, timeout=20).read().decode("utf8", "ignore")
        text = re.sub(r"<[^>]+>", " ", html)
        text = re.sub(r"\s+", " ", text)
        m = re.search(r"Confirmation statement.*?due by (\d{1,2} \w+ \d{4})", text)
        if m:
            chd = dt.datetime.strptime(m.group(1), "%d %B %Y").date()
            if chd < today:
                ch_overdue = chd
    except Exception:
        pass

    # CT600 dates: periods never exceed 12 months.
    ct_dues = []
    first_anniv_eve = add_years(inc, 1) - dt.timedelta(days=1)
    if first_ye > first_anniv_eve:
        ct_dues += [add_years(first_anniv_eve, 1), add_years(first_ye, 1)]
    else:
        ct_dues.append(add_years(first_ye, 1))
    ye = first_ye
    for _ in range(40):
        ye = dt.date(ye.year + 1, mm, dd)
        ct_dues.append(add_years(ye, 1))
    ct = next(d for d in sorted(ct_dues) if d >= today)
    return {
        "confirmation_statement": (ch_overdue or cs).isoformat(),
        "confirmation_statement_overdue": bool(ch_overdue),
        "confirmation_statement_days": ((ch_overdue or cs) - today).days,
        "ct600": ct.isoformat(),
        "ct600_days": (ct - today).days,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    R = load_json(RULES_FILE)
    cfg = load_json(R["config_file"])
    priv_path = os.path.expanduser(R.get("private_rules_file", ""))
    private = load_json(priv_path) if priv_path and os.path.exists(priv_path) else {}
    rules = compile_rules(R, private)
    od = Odoo(cfg)
    today = dt.date.today()

    acc = {a["code"]: a["id"] for a in od("account.account", "search_read", [], fields=["code"])}
    A = R["accounts"]
    comp = od("res.company", "search_read", [], fields=[
        "currency_id", "fiscalyear_lock_date", "hard_lock_date", "purchase_lock_date", "sale_lock_date"])[0]
    locks = [comp[k] for k in ("fiscalyear_lock_date", "hard_lock_date") if comp.get(k)]
    lock = max(locks) if locks else "1900-01-01"
    journals = {j["id"]: j for j in od("account.journal", "search_read", [("type", "=", "bank")],
                                       fields=["name", "currency_id", "default_account_id"])}
    bank_accounts = {j["default_account_id"][0] for j in journals.values() if j["default_account_id"]}

    lines = od("account.bank.statement.line", "search_read",
               [("is_reconciled", "=", False), ("date", ">", lock)],
               fields=["id", "date", "amount", "payment_ref", "journal_id", "move_id", "currency_id",
                       "amount_currency", "foreign_currency_id"], order="date,id")
    report = {"date": today.isoformat(), "lock_date": lock, "booked": [], "bills_matched": [],
              "transfers": [], "suspense": [], "flags": [], "checks": {}}
    partner_cache = {}

    def partner_id(name):
        if not name:
            return False
        if name not in partner_cache:
            ids = od("res.partner", "search", [("name", "=", name)], limit=1)
            partner_cache[name] = ids[0] if ids else od(
                "res.partner", "create", {"name": name, "is_company": True})
        return partner_cache[name]

    def suspense_line(sl):
        ml = od("account.move.line", "search_read",
                [("move_id", "=", sl["move_id"][0]), ("account_id", "not in", list(bank_accounts))],
                fields=["id", "balance", "account_id"])
        return ml[0] if ml else None

    def gbp(sl):
        ml = suspense_line(sl)
        return round(-ml["balance"], 2) if ml else None

    def cur(sl):
        return (sl["currency_id"] or journals[sl["journal_id"][0]]["currency_id"] or comp["currency_id"])[1]

    def info(sl, **extra):
        d = {"id": sl["id"], "date": sl["date"], "payee": sl["payment_ref"], "amount": sl["amount"],
             "currency": cur(sl), "gbp": gbp(sl), "journal": sl["journal_id"][1]}
        d.update(extra)
        return d

    # Possible double payments: same journal, ref and amount on the same day, open or already booked.
    def is_duplicate(sl):
        same = od("account.bank.statement.line", "search_count",
                  [("id", "!=", sl["id"]), ("journal_id", "=", sl["journal_id"][0]),
                   ("date", "=", sl["date"]), ("amount", "=", sl["amount"]),
                   ("payment_ref", "=", sl["payment_ref"])])
        return same > 0

    transfer_rx = [re.compile(p, re.I) for p in R["transfer_patterns"]]
    fee_rx = [re.compile(p, re.I) for p in R["fee_patterns"]]
    transfers = []

    for sl in lines:
        ref = (sl["payment_ref"] or "").strip()
        g = gbp(sl)
        if g is not None and abs(g) >= R["large_amount_gbp"]:
            report["flags"].append(info(sl, reason="large amount"))
        if any(rx.search(ref) for rx in transfer_rx):
            transfers.append(sl)
            continue
        if is_duplicate(sl):
            report["suspense"].append(info(sl, reason="possible double payment"))
            report["flags"].append(info(sl, reason="possible double payment"))
            continue
        if any(rx.search(ref) for rx in fee_rx):
            rule = {"account": A["bank_fees"], "partner": None, "note": "bank fee"}
        else:
            base = ref[len(R["refund_prefix"]):] if ref.lower().startswith(R["refund_prefix"].lower()) else ref
            rule = match_rule(rules, base)
        if not rule:
            report["suspense"].append(info(sl, reason="unknown payee"))
            continue
        ml = suspense_line(sl)
        if not ml:
            continue
        pid = partner_id(rule.get("partner"))
        # 1. An open bill or invoice with the same partner and amount in the same currency.
        bill_line = None
        if pid:
            cands = od("account.move.line", "search_read",
                       [("partner_id", "=", pid), ("account_id.account_type", "in",
                                                   ["liability_payable", "asset_receivable"]),
                        ("reconciled", "=", False), ("parent_state", "=", "posted"),
                        ("move_id.move_type", "in", ["in_invoice", "in_refund", "out_invoice", "out_refund"])],
                       fields=["id", "amount_residual_currency", "currency_id", "account_id", "move_id"])
            for c in cands:
                if c["currency_id"][1] == cur(sl) and abs(c["amount_residual_currency"] + sl["amount"]) < 0.005:
                    bill_line = c
                    break
        if args.dry_run:
            report["booked"].append(info(sl, account=rule["account"], partner=rule.get("partner"),
                                         bill=bill_line and bill_line["move_id"][1]))
            continue
        if bill_line:
            od("account.move.line", "write", [ml["id"]],
               {"account_id": bill_line["account_id"][0], "partner_id": pid})
            od.reconcile([ml["id"], bill_line["id"]])
            report["bills_matched"].append(info(sl, bill=bill_line["move_id"][1]))
        else:
            vals = {"account_id": acc[rule["account"]]}
            if pid:
                vals["partner_id"] = pid
            od("account.move.line", "write", [ml["id"]], vals)
            report["booked"].append(info(sl, account=rule["account"], partner=rule.get("partner")))

    # 2. Internal transfers and exchanges: pair the two sides on their GBP value.
    used = set()
    for a in transfers:
        if a["id"] in used:
            continue
        ga = gbp(a)
        best = None
        for b in transfers:
            if b["id"] in used or b["id"] == a["id"] or b["journal_id"][0] == a["journal_id"][0]:
                continue
            gb = gbp(b)
            if ga is None or gb is None or (ga > 0) == (gb > 0):
                continue
            days = abs((dt.date.fromisoformat(a["date"]) - dt.date.fromisoformat(b["date"])).days)
            diff = abs(ga + gb)
            if days <= 3 and diff <= max(1.0, 0.03 * abs(ga)):
                if best is None or diff < best[1]:
                    best = (b, diff)
        if not best:
            continue
        b = best[0]
        used |= {a["id"], b["id"]}
        if args.dry_run:
            report["transfers"].append({"a": info(a), "b": info(b)})
            continue
        ids = []
        for sl in (a, b):
            ml = suspense_line(sl)
            od("account.move.line", "write", [ml["id"]], {"account_id": acc[A["transfer"]]})
            ids.append(ml["id"])
        diff = round(gbp(a) + gbp(b), 2)
        if abs(diff) >= 0.005:
            misc = od("account.journal", "search", [("type", "=", "general")], limit=1)[0]
            name = f"Exchange difference {a['payment_ref']}"
            fx = od("account.move", "create", {"journal_id": misc, "date": max(a["date"], b["date"]),
                                                "ref": name, "line_ids": [
                (0, 0, {"account_id": acc[A["transfer"]], "name": name,
                        "debit": max(-diff, 0), "credit": max(diff, 0)}),
                (0, 0, {"account_id": acc[A["fx"]], "name": name,
                        "debit": max(diff, 0), "credit": max(-diff, 0)})]})
            od("account.move", "action_post", [fx])
            ids += od("account.move.line", "search", [("move_id", "=", fx), ("account_id", "=", acc[A["transfer"]])])
        od.reconcile(ids)
        report["transfers"].append({"a": info(a), "b": info(b), "fx_difference_gbp": diff})
    for sl in transfers:
        if sl["id"] not in used:
            report["suspense"].append(info(sl, reason="transfer, other side missing"))

    # 3. Checks.
    open_lines = od("account.bank.statement.line", "search_read", [("is_reconciled", "=", False)],
                    fields=["id", "move_id"])
    open_susp = 0.0
    for sl in open_lines:
        open_susp += sum(x["balance"] for x in od("account.move.line", "search_read",
                         [("move_id", "=", sl["move_id"][0]), ("account_id", "=", acc[A["suspense"]])],
                         fields=["balance"]))
    susp_bal = sum(x["balance"] for x in od("account.move.line", "search_read",
                   [("account_id", "=", acc[A["suspense"]]), ("parent_state", "=", "posted")], fields=["balance"]))
    tr_bal = sum(x["balance"] for x in od("account.move.line", "search_read",
                 [("account_id", "=", acc[A["transfer"]]), ("parent_state", "=", "posted")], fields=["balance"]))
    report["checks"] = {
        "open_bank_lines": len(open_lines),
        "suspense_balance_gbp": round(susp_bal, 2),
        "suspense_of_open_lines_gbp": round(open_susp, 2),
        "suspense_matches_open_lines": abs(susp_bal - open_susp) < 0.01,
        "transfer_account_gbp": round(tr_bal, 2),
        "transfer_account_zero": abs(tr_bal) < 0.01,
    }
    report["deadlines"] = deadlines(R, today)
    print(json.dumps(report, indent=1, default=str))


if __name__ == "__main__":
    sys.exit(main())
