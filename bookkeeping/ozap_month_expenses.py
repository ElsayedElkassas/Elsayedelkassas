#!/usr/bin/env python3
"""Excel list of all money out in one month, for the client to supply invoices.

Usage:
  python3 ozap_month_expenses.py            # month that just ended
  python3 ozap_month_expenses.py 2026-11    # a given month

Leaves out: bank fees, internal transfers, exchange differences and director's loan.
Writes bookkeeping/exports/OZAP_expenses_<YYYY-MM>.xlsx and prints the path.
"""
import sys, os, datetime as dt, calendar
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from odoo_rpc import connect, load_rules
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

HERE = os.path.dirname(os.path.abspath(__file__))
cfg = load_rules(os.path.join(HERE, "ozap_rules.json"))
x = connect(cfg)

if len(sys.argv) > 1 and sys.argv[1][:4].isdigit():
    y, mo = map(int, sys.argv[1].split("-"))
else:
    t = dt.date.today().replace(day=1) - dt.timedelta(days=1)
    y, mo = t.year, t.month
d0 = dt.date(y, mo, 1)
d1 = dt.date(y, mo, calendar.monthrange(y, mo)[1])

def acc(code):
    r = x("account.account", "search", [["code", "=", code]])
    return r[0] if r else None
A = cfg["accounts"]
excl = {acc(c) for c in [A["bank_fees"], A["transfer"], A["fx"]] + A["directors_loan"]} - {None}
journals = {j["id"]: j for j in x("account.journal", "search_read", [["type", "=", "bank"]],
                                    fields=["name", "currency_id", "default_account_id"])}
liq = {j["default_account_id"][0] for j in journals.values() if j["default_account_id"]}

L = x("account.bank.statement.line", "search_read",
      [["date", ">=", d0.isoformat()], ["date", "<=", d1.isoformat()], ["amount", "<", 0],
       ["journal_id", "in", list(journals)]],
      fields=["date", "payment_ref", "amount", "journal_id", "partner_id", "move_id"], order="date,id")
rows = []
for l in L:
    if (l["payment_ref"] or "").lower().startswith("fee for"):
        continue
    ml = x("account.move.line", "search_read", [["move_id", "=", l["move_id"][0]]],
           fields=["account_id", "balance", "partner_id"])
    other = [m for m in ml if m["account_id"][0] not in liq]
    if other and all(m["account_id"][0] in excl for m in other):
        continue
    bank = [m for m in ml if m["account_id"][0] in liq]
    j = journals[l["journal_id"][0]]
    cur = j["currency_id"][1] if j["currency_id"] else "GBP"
    sup = (l["partner_id"] or [0, ""])[1] or next((m["partner_id"][1] for m in other if m["partner_id"]), "")
    rows.append([dt.date.fromisoformat(l["date"]), sup, l["payment_ref"], -l["amount"], cur,
                 -(bank[0]["balance"] if bank else l["amount"]), j["name"], ""])

wb = Workbook(); ws = wb.active; ws.title = "Money out %s" % d0.strftime("%b %Y")
navy = "1F2A44"
ws["A1"] = "OZAP LIMITED: money out %s" % d0.strftime("%B %Y")
ws["A1"].font = Font(bold=True, size=14, color=navy)
ws["A2"] = "Please send the invoice for each line, or add a short note in the last column if there is none."
ws["A2"].font = Font(italic=True, color="555555")
hdr = ["Date", "Supplier", "Bank description", "Amount", "Currency", "Amount in GBP", "Bank account", "Invoice sent? / What was it for?"]
ws.append([]); ws.append(hdr)
thin = Side(style="thin", color="D0D4DC")
for c in range(1, 9):
    cell = ws.cell(row=4, column=c)
    cell.font = Font(bold=True, color="FFFFFF"); cell.fill = PatternFill("solid", fgColor=navy)
    cell.alignment = Alignment(vertical="center", wrap_text=True)
for r in rows:
    ws.append(r)
last = ws.max_row
for r in range(5, last + 1):
    ws.cell(r, 1).number_format = "DD-MM-YYYY"
    ws.cell(r, 4).number_format = "#,##0.00"
    ws.cell(r, 6).number_format = "£#,##0.00"
    ws.cell(r, 8).fill = PatternFill("solid", fgColor="FFF6D6")
    for c in range(1, 9):
        ws.cell(r, c).border = Border(bottom=thin)
tr = last + 1
ws.cell(tr, 5, "Total").font = Font(bold=True)
ws.cell(tr, 6, "=SUM(F5:F%d)" % last if last >= 5 else 0).font = Font(bold=True)
ws.cell(tr, 6).number_format = "£#,##0.00"
for i, w in enumerate([12, 28, 50, 12, 10, 15, 16, 40], 1):
    ws.column_dimensions[get_column_letter(i)].width = w
ws.freeze_panes = "A5"
os.makedirs(os.path.join(HERE, "exports"), exist_ok=True)
path = os.path.join(HERE, "exports", "OZAP_expenses_%s.xlsx" % d0.strftime("%Y-%m"))
wb.save(path)
print(path)
print("lines", len(rows), "total_gbp", round(sum(r[5] for r in rows), 2))
