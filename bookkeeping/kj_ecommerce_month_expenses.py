#!/usr/bin/env python3
"""Monthly list of money out for KJ ECOMMERCE LIMITED, for the client to supply invoices.

  ODOO_API_KEY=... python3 bookkeeping/kj_ecommerce_month_expenses.py [--month 2026-12] [--out file.xlsx]

Default month: the month before today. Leaves out bank fees, internal transfers,
exchange differences and the director's loan (accounts and patterns in the rules file).
"""
import argparse
import datetime as dt
import os
import re
import sys

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from odoo_books import Odoo, load_rules, match_rule  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
RULES = os.path.join(HERE, "kj_ecommerce_rules.json")


def rule_name(cfg, ref, amount):
    r = match_rule(cfg, ref, amount)
    return r["name"] if r else re.sub(r"\s+\d{4,}.*$", "", ref)


def prev_month(today):
    first = today.replace(day=1)
    last = first - dt.timedelta(days=1)
    return last.strftime("%Y-%m")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--month")
    ap.add_argument("--out")
    a = ap.parse_args()
    cfg = load_rules(RULES)
    month = a.month or prev_month(dt.date.today())
    y, m = map(int, month.split("-"))
    start = dt.date(y, m, 1)
    end = (dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1))
    out = a.out or os.path.join(os.getcwd(), f"{cfg['client']}_money_out_{month}.xlsx")

    o = Odoo(cfg)
    journals = {j["id"]: j for j in o.call("account.journal", "search_read", [("type", "=", "bank")],
                                           fields=["name", "currency_id"])}
    excl = set(cfg.get("monthly_exclude_accounts", []))
    pats = cfg.get("monthly_exclude_patterns", [])
    lines = o.call("account.bank.statement.line", "search_read",
                   [("date", ">=", start.isoformat()), ("date", "<=", end.isoformat()),
                    ("amount", "<", 0), ("journal_id", "in", list(journals))],
                   fields=["date", "amount", "journal_id", "payment_ref", "partner_id", "partner_name", "move_id"],
                   order="date,id")
    bank_acc = {a_["id"] for a_ in o.call("account.account", "search_read",
                                          [("account_type", "=", "asset_cash")], fields=["id"])}
    rows = []
    for l in lines:
        ref = l["payment_ref"] or ""
        if any(re.search(p, ref, re.I) for p in pats):
            continue
        mls = o.call("account.move.line", "search_read", [("move_id", "=", l["move_id"][0])],
                     fields=["account_id", "balance"])
        cp = [x for x in mls if x["account_id"][0] not in bank_acc]
        codes = {x["account_id"][1].split()[0] for x in cp}
        if codes & excl:
            continue
        gbp = -sum(x["balance"] for x in cp)
        ccy = journals[l["journal_id"][0]]["currency_id"]
        ccy = ccy[1] if ccy else "GBP"
        supplier = (l["partner_id"] and l["partner_id"][1]) or l["partner_name"] or rule_name(cfg, ref, l["amount"])
        rows.append([dt.date.fromisoformat(l["date"]), supplier, ref, -l["amount"], ccy, round(-gbp, 2),
                     journals[l["journal_id"][0]]["name"], ""])

    wb = Workbook()
    ws = wb.active
    ws.title = month
    head = ["Date", "Supplier", "Bank description", "Amount", "Currency", "Amount in GBP",
            "Bank account", "Invoice sent? / What was it for?"]
    ws.append(head)
    for c in ws[1]:
        c.font = Font(name="Nunito Sans", bold=True, color="0D1B2A")
        c.alignment = Alignment(vertical="center", wrap_text=True)
    for r in rows:
        ws.append(r)
    n = len(rows) + 1
    ws.append([])
    ws.append(["", "", "Total in GBP", "", "", f"=SUM(F2:F{n})", "", ""])
    ws.cell(row=n + 2, column=3).font = Font(name="Nunito Sans", bold=True)
    ws.cell(row=n + 2, column=6).font = Font(name="Nunito Sans", bold=True)
    for r in range(2, n + 3):
        for c in range(1, 9):
            if not ws.cell(row=r, column=c).font.bold:
                ws.cell(row=r, column=c).font = Font(name="Nunito Sans")
        ws.cell(row=r, column=1).number_format = "dd-mm-yyyy"
        ws.cell(row=r, column=4).number_format = "#,##0.00"
        ws.cell(row=r, column=6).number_format = "#,##0.00"
        ws.cell(row=r, column=8).fill = PatternFill("solid", fgColor="FFFFB3")
    for i, w in enumerate([12, 28, 48, 12, 9, 14, 26, 40], 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:H{n}"
    wb.save(out)
    print(f"{out}\n{len(rows)} payments, total £{sum(r[5] for r in rows):,.2f}")


if __name__ == "__main__":
    main()
