#!/usr/bin/env python3
"""Excel list of all money out in one month for STIJN E-COM LTD.

Excludes lines booked on the accounts in month_list_exclude_accounts
(bank fees, transfer account, exchange differences, director's loan,
intercompany advances). Lines still on suspense are included.

Usage: stijn_ecom_month_expenses.py [--month YYYY-MM] [--out file.xlsx]
Default month: the month before today.
"""
import argparse
import calendar
import re
import sys
from datetime import date, timedelta
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

sys.path.insert(0, str(Path(__file__).resolve().parent))
from odoo_conn import Odoo, load_rules  # noqa: E402

CLIENT = "stijn_ecom"


def clean(label):
    s = re.sub(r"^to\s+", "", label or "", flags=re.I)
    s = re.sub(r"\s+\d{1,2}-\d{1,2}-\d{4}$", "", s)
    s = re.sub(r"\*\w*\d\w*$", "", s)
    return s.strip(" *-")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--month")
    ap.add_argument("--out")
    a = ap.parse_args()
    if a.month:
        y, m = map(int, a.month.split("-"))
    else:
        prev = date.today().replace(day=1) - timedelta(days=1)
        y, m = prev.year, prev.month
    start, end = date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])

    cfg = load_rules(CLIENT)
    od = Odoo(CLIENT, cfg)
    x = od.x
    excl = {od.acc(c) for c in cfg["month_list_exclude_accounts"]}
    journals = {j["id"]: j for j in x("account.journal", "search_read", [[("type", "in", ["bank", "cash"])]],
                                       {"fields": ["name", "currency_id", "default_account_id"]})}
    liq = {j["default_account_id"][0] for j in journals.values() if j["default_account_id"]}
    lines = x("account.bank.statement.line", "search_read",
              [[("date", ">=", start.isoformat()), ("date", "<=", end.isoformat()), ("amount", "<", 0),
                ("journal_id", "in", list(journals))]],
              {"fields": ["date", "amount", "payment_ref", "partner_id", "journal_id", "move_id"], "order": "date,id"})
    mls = x("account.move.line", "search_read", [[("move_id", "in", [l["move_id"][0] for l in lines])]],
            {"fields": ["move_id", "account_id", "balance", "partner_id"]})
    by_move = {}
    for ml in mls:
        by_move.setdefault(ml["move_id"][0], []).append(ml)

    rows = []
    for l in lines:
        ms = by_move.get(l["move_id"][0], [])
        cp = [mm for mm in ms if mm["account_id"][0] not in liq]
        if cp and all(mm["account_id"][0] in excl for mm in cp):
            continue
        gbp = -sum(mm["balance"] for mm in ms if mm["account_id"][0] in liq)
        j = journals[l["journal_id"][0]]
        lab = (l["payment_ref"] or "").lower()
        rule = next((r for r in cfg["rules"] if r["match"] in lab and r.get("supplier")), None)
        partner = rule["supplier"] if rule else (l["partner_id"][1] if l["partner_id"] else next(
            (mm["partner_id"][1] for mm in cp if mm["partner_id"]), None))
        rows.append([l["date"], partner or clean(l["payment_ref"]), l["payment_ref"], -l["amount"],
                     j["currency_id"][1] if j["currency_id"] else "GBP", round(gbp, 2), j["name"], ""])

    wb = Workbook()
    ws = wb.active
    ws.title = f"{y}-{m:02d}"
    head = ["Date", "Supplier", "Bank description", "Amount", "Currency", "Amount in GBP", "Bank account",
            "Invoice sent? / What was it for?"]
    ws.append(head)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F2A44")
        c.alignment = Alignment(vertical="center")
    for r in rows:
        ws.append(r)
    n = len(rows) + 1
    ws.append(["Total", "", "", "", "", f"=SUM(F2:F{n})", "", ""])
    ws.cell(n + 1, 1).font = Font(bold=True)
    ws.cell(n + 1, 6).font = Font(bold=True)
    for i in range(2, n + 2):
        ws.cell(i, 4).number_format = "#,##0.00"
        ws.cell(i, 6).number_format = "#,##0.00"
    for i, w in enumerate([12, 32, 50, 12, 10, 14, 22, 40], 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"
    out = Path(a.out or f"{CLIENT}_money_out_{y}-{m:02d}.xlsx")
    wb.save(out)
    print(f"{out} | {len(rows)} lines | GBP {round(sum(r[5] for r in rows), 2)}")


if __name__ == "__main__":
    main()
