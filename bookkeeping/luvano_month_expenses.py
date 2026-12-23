#!/usr/bin/env python3
"""Excel list of all money out in one month for LUVANO LTD, to ask the client for invoices.

Leaves out bank fees, internal transfers and conversions, exchange differences and director's loan.

Usage:
    python3 bookkeeping/luvano_month_expenses.py                 # month that just ended
    python3 bookkeeping/luvano_month_expenses.py 2026-11 [--out DIR]

Needs ODOO_USERNAME and ODOO_API_KEY in the environment. Prints the path of the file.
"""
import argparse
import datetime as dt
import sys
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

sys.path.insert(0, str(Path(__file__).resolve().parent))
from luvano_daily_run import Odoo, load_rules, norm  # noqa: E402


def month_bounds(ym):
    y, m = map(int, ym.split("-"))
    start = dt.date(y, m, 1)
    end = (dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1))
    return start, end


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("month", nargs="?")
    ap.add_argument("--out", default=str(Path.cwd()))
    a = ap.parse_args()
    if not a.month:
        last = dt.date.today().replace(day=1) - dt.timedelta(days=1)
        a.month = f"{last.year}-{last.month:02d}"
    start, end = month_bounds(a.month)
    cfg = load_rules()
    o = Odoo(cfg)
    acc = cfg["accounts"]
    skip_accounts = {acc["bank_fees"], acc["transfer"], acc["fx"], *acc["directors_loan"]}
    skip_text = list(cfg["transfer_patterns"]) + ["payment fee", "bank fee"]

    journals = {j["id"]: j for j in o("account.journal", "search_read", [["type", "in", ["bank", "cash", "credit"]]],
                                       fields=["name", "default_account_id"])}
    sts = o("account.bank.statement.line", "search_read",
            [["date", ">=", start.isoformat()], ["date", "<=", end.isoformat()], ["amount", "<", 0]],
            fields=["date", "journal_id", "payment_ref", "partner_id", "amount", "currency_id", "move_id"], order="date,id")
    amls = o("account.move.line", "search_read", [["move_id", "in", [s["move_id"][0] for s in sts]]],
             fields=["move_id", "account_id", "balance"]) if sts else []
    by_move = {}
    for l in amls:
        by_move.setdefault(l["move_id"][0], []).append(l)

    rows = []
    for s in sts:
        lines = by_move.get(s["move_id"][0], [])
        bank_acc = journals[s["journal_id"][0]]["default_account_id"][0]
        other = {l["account_id"][1].split()[0] for l in lines if l["account_id"][0] != bank_acc}
        if other & skip_accounts or any(p in norm(s["payment_ref"]) for p in skip_text):
            continue
        gbp = sum(l["balance"] for l in lines if l["account_id"][0] == bank_acc)
        rows.append([s["date"], (s["partner_id"] or [0, ""])[1] or "", s["payment_ref"] or "", -s["amount"],
                     s["currency_id"][1], round(-gbp, 2), s["journal_id"][1], ""])

    wb = Workbook()
    ws = wb.active
    ws.title = a.month
    head = ["Date", "Supplier", "Bank description", "Amount", "Currency", "Amount in GBP", "Bank account",
            "Invoice sent? / What was it for?"]
    ws.append(head)
    for r in rows:
        ws.append(r)
    ws.append([])
    ws.append(["", "", "Total", "", "", round(sum(r[5] for r in rows), 2)])
    bold = Font(bold=True, color="FFFFFF")
    for c in ws[1]:
        c.font, c.fill = bold, PatternFill("solid", fgColor="1F2A44")
        c.alignment = Alignment(wrap_text=True, vertical="center")
    ws[ws.max_row][2].font = ws[ws.max_row][5].font = Font(bold=True)
    for i, w in enumerate([12, 28, 60, 12, 10, 14, 22, 40], 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    for row in ws.iter_rows(min_row=2, min_col=4, max_col=6):
        for c in row:
            if isinstance(c.value, (int, float)):
                c.number_format = "#,##0.00"
    ws.freeze_panes = "A2"
    out = Path(a.out) / f"LUVANO_money_out_{a.month}.xlsx"
    wb.save(out)
    print(out)
    print(f"{len(rows)} payments, GBP {sum(r[5] for r in rows):,.2f}", file=sys.stderr)


if __name__ == "__main__":
    main()
