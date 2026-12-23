#!/usr/bin/env python3
"""Excel list of all money out in one month, for the client to supply invoices.

Leaves out bank fees, internal transfers, exchange differences, director's loan
and the Shopify/Stripe clearing accounts (see exclude_from_month_list in the rules).

Usage:
    python3 seravision_month_expenses.py --month 2026-12 --out /path/to/list.xlsx
    python3 seravision_month_expenses.py            # the month that just ended
"""
import argparse
import datetime as dt
import os
import sys

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from seravision_daily_run import RULES_FILE, Odoo, load_json  # noqa: E402


def main():
    today = dt.date.today()
    last = today.replace(day=1) - dt.timedelta(days=1)
    ap = argparse.ArgumentParser()
    ap.add_argument("--month", default=last.strftime("%Y-%m"))
    ap.add_argument("--out")
    args = ap.parse_args()

    R = load_json(RULES_FILE)
    od = Odoo(load_json(R["config_file"]))
    y, m = map(int, args.month.split("-"))
    start = dt.date(y, m, 1)
    end = (dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1))
    out = args.out or os.path.join(os.getcwd(), f"{R['client']}_money_out_{args.month}.xlsx")

    journals = {j["id"]: j for j in od("account.journal", "search_read", [("type", "=", "bank")],
                                       fields=["name", "currency_id", "default_account_id"])}
    bank_accounts = {j["default_account_id"][0] for j in journals.values() if j["default_account_id"]}
    company_cur = od("res.company", "search_read", [], fields=["currency_id"])[0]["currency_id"][1]
    excl = set(R["exclude_from_month_list"])

    lines = od("account.bank.statement.line", "search_read",
               [("date", ">=", start.isoformat()), ("date", "<=", end.isoformat()), ("amount", "<", 0)],
               fields=["date", "amount", "payment_ref", "journal_id", "move_id", "currency_id", "partner_id"],
               order="date,id")
    rows = []
    for sl in lines:
        cps = od("account.move.line", "search_read",
                 [("move_id", "=", sl["move_id"][0]), ("account_id", "not in", list(bank_accounts))],
                 fields=["account_id", "partner_id", "balance"])
        if not cps:
            continue
        code = cps[0]["account_id"][1].split()[0]
        if code in excl:
            continue
        partner = (cps[0]["partner_id"] or sl["partner_id"] or [0, ""])[1]
        cur = (sl["currency_id"] or journals[sl["journal_id"][0]]["currency_id"] or [0, company_cur])[1]
        rows.append([dt.date.fromisoformat(sl["date"]), partner or sl["payment_ref"], sl["payment_ref"],
                     -sl["amount"], cur, round(cps[0]["balance"], 2), journals[sl["journal_id"][0]]["name"], ""])

    wb = Workbook()
    ws = wb.active
    ws.title = start.strftime("%B %Y")
    ws["A1"] = f"Money out {start.strftime('%B %Y')}. Please send the invoice for each payment, or add a one-line note in the last column if there is none."
    ws["A1"].font = Font(bold=True)
    head = ["Date", "Supplier", "Bank description", "Amount", "Currency", f"Amount in {company_cur}",
            "Bank account", "Invoice sent? / What was it for?"]
    ws.append([])
    ws.append(head)
    thin = Side(style="thin", color="BBBBBB")
    for c in ws[3]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F3A5F")
    for r in rows:
        ws.append(r)
    n = len(rows)
    for row in ws.iter_rows(min_row=4, max_row=3 + n):
        row[0].number_format = "DD-MM-YYYY"
        row[3].number_format = "#,##0.00"
        row[5].number_format = "#,##0.00"
        row[7].fill = PatternFill("solid", fgColor="FFF2CC")
        for c in row:
            c.border = Border(top=thin, bottom=thin, left=thin, right=thin)
    ws.append([])
    ws.append(["Total", "", "", "", "", f"=SUM(F4:F{3 + n})" if n else 0])
    ws.cell(ws.max_row, 1).font = Font(bold=True)
    ws.cell(ws.max_row, 6).number_format = "#,##0.00"
    for col, w in zip("ABCDEFGH", [12, 34, 44, 12, 10, 14, 18, 40]):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A4"
    for row in ws.iter_rows(min_row=4):
        for c in row:
            c.alignment = Alignment(vertical="top")
    wb.save(out)
    print(f"{out}\n{n} payments")


if __name__ == "__main__":
    main()
