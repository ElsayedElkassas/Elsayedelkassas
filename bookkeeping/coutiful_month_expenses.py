#!/usr/bin/env python3
"""Monthly list of money out for COUTIFUL LIMITED, for the client to supply invoices.

Excludes bank fees, internal transfers, exchange differences and director's loan.
Columns: date, supplier, bank description, amount, currency, amount in GBP,
bank account, "Invoice sent? / What was it for?" (prefilled when a bill with a
document is already matched in Odoo).

Usage:
    python3 bookkeeping/coutiful_month_expenses.py            # previous month
    python3 bookkeeping/coutiful_month_expenses.py 2026-11    # given month
Writes bookkeeping/output/Coutiful_money_out_<YYYY-MM>.xlsx and prints the path.
"""
import calendar
import datetime as dt
import json
import os
import sys

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from odoo_rpc import Odoo  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "output")


def month_range(arg):
    if arg:
        y, m = map(int, arg.split("-"))
    else:
        first = dt.date.today().replace(day=1)
        prev = first - dt.timedelta(days=1)
        y, m = prev.year, prev.month
    return dt.date(y, m, 1), dt.date(y, m, calendar.monthrange(y, m)[1])


def collect(od, cfg, start, end):
    acc = cfg["accounts"]
    excluded = {od.account_id(acc[k]) for k in ("bank_fees", "transfer", "exchange", "directors_loan")}
    creditors = od.account_id(acc["creditors"])
    lines = od.x("account.bank.statement.line", "search_read",
                 [("date", ">=", start.isoformat()), ("date", "<=", end.isoformat()), ("amount", "<", 0)],
                 fields=["date", "amount", "payment_ref", "journal_id", "move_id", "partner_id", "partner_name",
                         "currency_id"],
                 order="date,id")
    rows = []
    for l in lines:
        amls = od.x("account.move.line", "search_read",
                    [("move_id", "=", l["move_id"][0]),
                     ("account_id.account_type", "not in", ["asset_cash", "liability_credit_card"])],
                    fields=["id", "account_id", "partner_id", "balance", "matched_credit_ids", "full_reconcile_id"])
        if not amls or any(a["account_id"][0] in excluded for a in amls):
            continue
        a = amls[0]
        supplier = (a["partner_id"] or l["partner_id"] or [0, l.get("partner_name") or ""])[1]
        note = ""
        if a["account_id"][0] == creditors and a["matched_credit_ids"]:
            parts = od.x("account.partial.reconcile", "read", a["matched_credit_ids"], fields=["credit_move_id"])
            bill_moves = od.x("account.move.line", "read", [p["credit_move_id"][0] for p in parts], fields=["move_id"])
            bills = od.x("account.move", "read", list({b["move_id"][0] for b in bill_moves}),
                         fields=["name", "ref", "move_type"])
            bills = [b for b in bills if b["move_type"] in ("in_invoice", "in_refund")]
            if bills:
                docs = od.x("ir.attachment", "search_count",
                            [("res_model", "=", "account.move"), ("res_id", "in", [b["id"] for b in bills])])
                if docs:
                    note = "Invoice received (" + ", ".join(b["ref"] or b["name"] for b in bills) + ")"
        rows.append({
            "date": dt.date.fromisoformat(l["date"]),
            "supplier": supplier,
            "description": l["payment_ref"] or "",
            "amount": abs(l["amount"]),
            "currency": l["currency_id"][1] if l["currency_id"] else "GBP",
            "gbp": abs(a["balance"]),
            "bank": l["journal_id"][1],
            "note": note,
        })
    return rows


def write_xlsx(rows, start, company):
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, f"Coutiful_money_out_{start:%Y-%m}.xlsx")
    F = "Arial"
    hdr, hfill = Font(name=F, bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F2A44")
    base, bold = Font(name=F), Font(name=F, bold=True)
    yellow = PatternFill("solid", fgColor="FFF2CC")
    thin = Side(style="thin", color="BFBFBF")
    nf = "#,##0.00;(#,##0.00);-"
    wb = Workbook()
    ws = wb.active
    ws.title = f"{start:%b %Y}"
    ws["A1"] = f"{company} - Money out {start:%B %Y}"
    ws["A1"].font = Font(name=F, bold=True, size=13)
    ws["A2"] = (f"All payments out in {start:%B %Y} from Odoo, excluding bank fees, internal transfers, "
                f"exchange differences and director's loan. Generated {dt.date.today():%d-%m-%Y}.")
    ws["A2"].font = Font(name=F, italic=True, color="595959")
    ws["A3"] = "Please fill in the yellow column: send the invoice, or write what the payment was for."
    ws["A3"].font = Font(name=F, italic=True, color="595959")
    heads = ["Date", "Supplier", "Bank description", "Amount", "Currency", "Amount (GBP)", "Bank account",
             "Invoice sent? / What was it for?"]
    for i, h in enumerate(heads, 1):
        c = ws.cell(5, i, h)
        c.font, c.fill = hdr, hfill
        c.alignment = Alignment(wrap_text=True, vertical="center")
    r = 6
    for row in rows:
        vals = [row["date"], row["supplier"], row["description"], row["amount"], row["currency"],
                row["gbp"], row["bank"], row["note"] or None]
        for i, v in enumerate(vals, 1):
            c = ws.cell(r, i, v)
            c.font, c.border = base, Border(bottom=thin)
        ws.cell(r, 1).number_format = "dd-mm-yyyy"
        ws.cell(r, 4).number_format = nf
        ws.cell(r, 6).number_format = nf
        if not row["note"]:
            ws.cell(r, 8).fill = yellow
        r += 1
    last = r - 1
    ws.cell(r, 5, "Total").font = bold
    c = ws.cell(r, 6, f"=SUM(F6:F{last})" if last >= 6 else 0)
    c.font, c.number_format = bold, nf
    c.border = Border(top=Side(style="thin"), bottom=Side(style="double"))
    for col, w in zip("ABCDEFGH", [12, 34, 52, 12, 10, 14, 18, 44]):
        ws.column_dimensions[col].width = w
    ws.row_dimensions[5].height = 30
    ws.freeze_panes = "A6"
    wb.save(path)
    return path


def main():
    start, end = month_range(sys.argv[1] if len(sys.argv) > 1 else None)
    with open(os.path.join(HERE, "coutiful_rules.json")) as fh:
        cfg = json.load(fh)
    od = Odoo()
    rows = collect(od, cfg, start, end)
    path = write_xlsx(rows, start, cfg["company"])
    open_rows = [r for r in rows if not r["note"]]
    print(json.dumps({"file": path, "month": f"{start:%Y-%m}", "payments": len(rows),
                      "total_gbp": round(sum(r["gbp"] for r in rows), 2),
                      "without_invoice": len(open_rows),
                      "without_invoice_gbp": round(sum(r["gbp"] for r in open_rows), 2)}, indent=1))


if __name__ == "__main__":
    main()
