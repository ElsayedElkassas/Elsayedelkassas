#!/usr/bin/env python3
"""Monthly list of money out for Growl Creative Ltd, for the client to supply invoices.

Leaves out bank fees, transfers between own accounts, exchange differences and the
director's loan account.

Usage:
    python3 bookkeeping/growl_creative_month_expenses.py                 # previous month
    python3 bookkeeping/growl_creative_month_expenses.py 2026-11         # a given month
    python3 bookkeeping/growl_creative_month_expenses.py 2026-11 out.xlsx

Needs ODOO_API_KEY in the environment (see growl_creative_daily_run.py).
"""
import datetime as dt
import os
import sys

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from growl_creative_daily_run import Odoo, load_rules  # noqa: E402

SYM = {"GBP": "£", "EUR": "€", "USD": "$"}


def month_bounds(arg):
    if arg:
        y, m = map(int, arg.split("-"))
        first = dt.date(y, m, 1)
    else:
        t = dt.date.today().replace(day=1)
        first = (t - dt.timedelta(days=1)).replace(day=1)
    nxt = (first + dt.timedelta(days=32)).replace(day=1)
    return first, nxt - dt.timedelta(days=1)


def build(month=None, out=None):
    cfg = load_rules()
    od = Odoo(cfg)
    first, last = month_bounds(month)
    a = cfg["accounts"]
    skip_codes = {a["bank_fees"], a["transfer"], a["fx"], a["directors_loan"]}
    lines = od.x("account.bank.statement.line", "search_read",
                 [["date", ">=", first.isoformat()], ["date", "<=", last.isoformat()], ["amount", "<", 0]],
                 fields=["date", "amount", "payment_ref", "partner_id", "journal_id", "currency_id", "move_id", "is_reconciled"],
                 order="date,id")
    rows = []
    for l in lines:
        mls = od.x("account.move.line", "search_read", [["move_id", "=", l["move_id"][0]]],
                   fields=["account_id", "balance", "partner_id", "matched_debit_ids", "matched_credit_ids"])
        # judge the payment by its main counterpart line, so a few pence of FX does not hide it
        main = max((m for m in mls if m["balance"] > 0), key=lambda m: m["balance"], default=None)
        if not main or main["account_id"][1].split(" ")[0] in skip_codes:
            continue
        gbp = round(-sum(m["balance"] for m in mls if m["balance"] < 0), 2)
        supplier = (l["partner_id"] and l["partner_id"][1]) or next((m["partner_id"][1] for m in mls if m["partner_id"]), "")
        has_doc = bool(od.x("ir.attachment", "search_count", [["res_model", "=", "account.move"], ["res_id", "=", l["move_id"][0]]]))
        matched = any(m["matched_debit_ids"] or m["matched_credit_ids"] for m in mls)
        note = "Invoice in Odoo" if (has_doc or matched) else ""
        rows.append([dt.date.fromisoformat(l["date"]), supplier, l["payment_ref"], -l["amount"], l["currency_id"][1], gbp,
                     l["journal_id"][1].replace(f" ({l['currency_id'][1]})", ""), note])

    wb = Workbook()
    ws = wb.active
    ws.title = first.strftime("%B %Y")
    f = lambda **k: Font(name="Arial", size=11, **k)
    ws.append(["Date", "Supplier", "Bank description", "Amount", "Currency", "Amount in GBP", "Bank account", "Invoice sent? / What was it for?"])
    for c in ws[1]:
        c.font = f(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F3864")
    for r in rows:
        ws.append(r)
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.font = f()
        row[0].number_format = "dd-mm-yyyy"
        row[3].number_format = "#,##0.00"
        row[5].number_format = "£#,##0.00"
    for col, w in zip("ABCDEFGH", [12, 28, 48, 12, 10, 14, 30, 38]):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A2"
    out = out or f"Growl_Creative_expenses_{first:%Y-%m}.xlsx"
    wb.save(out)
    return out, len(rows), sum(1 for r in rows if not r[7])


if __name__ == "__main__":
    month = sys.argv[1] if len(sys.argv) > 1 else None
    out = sys.argv[2] if len(sys.argv) > 2 else None
    path, n, missing = build(month, out)
    print(f"{path}: {n} payments, {missing} without invoice")
