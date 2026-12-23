#!/usr/bin/env python3
"""Monthly list of money out for ADAMBARA LTD, to ask the client for invoices.

Lists every outgoing bank line of the month, in all bank journals and
currencies, without bank fees, own transfers, exchange differences, the
director's loan and Stripe/Shopify clearing lines (see
exclude_from_month_list in the rules file). Lines still on suspense are
included and marked.

Usage:
    python3 adambara_month_expenses.py               # month that just ended
    python3 adambara_month_expenses.py 2026-11       # a given month
    python3 adambara_month_expenses.py 2026-11 --out /path/file.xlsx
Prints a JSON summary; writes the Excel file.
"""
import argparse
import datetime as dt
import json
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from odoo_rpc import Odoo, load_rules

CLIENT = "adambara"
CLEARING = ["123300", "123310"]


def prev_month(today):
    first = today.replace(day=1)
    last = first - dt.timedelta(days=1)
    return last.strftime("%Y-%m")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("month", nargs="?", help="YYYY-MM, default: the month that just ended")
    ap.add_argument("--out", help="xlsx path")
    a = ap.parse_args()
    month = a.month or prev_month(dt.date.today())
    start = dt.date.fromisoformat(month + "-01")
    end = (start.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)

    rules = load_rules(CLIENT)
    x = Odoo(CLIENT, rules)
    excl = {x.account_id(c) for c in rules["exclude_from_month_list"] + CLEARING if x("account.account", "search", [["code", "=", c]])}
    susp = x.account_id(rules["accounts"]["suspense"])
    journals = {j["id"]: j for j in x("account.journal", "search_read", [["type", "=", "bank"]],
                                     fields=["name", "code", "currency_id", "default_account_id"])}
    liq = {j["default_account_id"][0] for j in journals.values()}

    L = x("account.bank.statement.line", "search_read", [["journal_id", "in", list(journals)], ["amount", "<", 0],
          ["date", ">=", start.isoformat()], ["date", "<=", end.isoformat()]],
          fields=["date", "journal_id", "amount", "payment_ref", "partner_id", "partner_name", "move_id"], order="date,id")
    mls = x("account.move.line", "search_read", [["move_id", "in", [l["move_id"][0] for l in L]]],
            fields=["move_id", "account_id", "balance"]) if L else []

    rows = []
    for l in L:
        mine = [m for m in mls if m["move_id"][0] == l["move_id"][0]]
        cps = [m for m in mine if m["account_id"][0] not in liq]
        if cps and all(m["account_id"][0] in excl for m in cps):
            continue
        gbp = -round(sum(m["balance"] for m in mine if m["account_id"][0] in liq), 2)
        j = journals[l["journal_id"][0]]
        on_susp = any(m["account_id"][0] == susp for m in cps)
        rows.append({
            "date": l["date"],
            "supplier": (l["partner_id"] or [0, ""])[1] or l["partner_name"] or "",
            "description": l["payment_ref"] or "",
            "amount": -l["amount"],
            "currency": (j["currency_id"] or [0, rules["company_currency"]])[1],
            "gbp": gbp,
            "bank": j["name"],
            "booked_as": "unknown (suspense)" if on_susp else ", ".join(m["account_id"][1] for m in cps),
        })

    out = Path(a.out) if a.out else Path.cwd() / f"{CLIENT}_money_out_{month}.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = month
    head = ["Date", "Supplier", "Bank description", "Amount", "Currency", "Amount in GBP", "Bank account", "Invoice sent? / What was it for?"]
    ws.append(head)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F2A44")
        c.alignment = Alignment(vertical="center", wrap_text=True)
    for r in rows:
        ws.append([dt.date.fromisoformat(r["date"]), r["supplier"], r["description"], r["amount"], r["currency"], r["gbp"], r["bank"], ""])
    n = len(rows) + 1
    if rows:
        ws.append(["Total", "", "", "", "", f"=SUM(F2:F{n})", "", ""])
        ws.cell(n + 1, 1).font = ws.cell(n + 1, 6).font = Font(bold=True)
    for r in range(2, n + 2):
        ws.cell(r, 1).number_format = "dd-mm-yyyy"
        ws.cell(r, 4).number_format = "#,##0.00"
        ws.cell(r, 6).number_format = "£#,##0.00"
    for i, w in enumerate([12, 30, 55, 12, 10, 15, 16, 40], 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"
    wb.save(out)
    print(json.dumps({"month": month, "file": str(out), "lines": len(rows),
                      "total_gbp": round(sum(r["gbp"] for r in rows), 2), "rows": rows}, indent=2))


if __name__ == "__main__":
    main()
