"""Excel list of last month's expenses for CAPAX LTD, for the client to supply invoices.
Usage: python3 month_expenses.py [YYYY-MM]   (default: previous month)
Excludes bank fees, internal transfers, FX, director's loan."""
import sys, datetime
sys.path.insert(0, '/tmp/claude-0/s/401597780438/scratchpad')
from odoo import call
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment

if len(sys.argv) > 1:
    y, m = map(int, sys.argv[1].split('-'))
else:
    t = datetime.date.today().replace(day=1) - datetime.timedelta(days=1)
    y, m = t.year, t.month
start = datetime.date(y, m, 1)
end = (start.replace(day=28) + datetime.timedelta(days=4)).replace(day=1) - datetime.timedelta(days=1)
EXCL = {'791000', '122001', '770000', '234000'}

sts = call('account.bank.statement.line', 'search_read',
           [['date', '>=', str(start)], ['date', '<=', str(end)], ['amount', '<', 0]],
           fields=['date', 'journal_id', 'amount', 'currency_id', 'payment_ref', 'partner_id', 'move_id'], order='date,id')
rows = []
for s in sts:
    ml = call('account.move.line', 'search_read', [['move_id', '=', s['move_id'][0]], ['account_id.account_type', '!=', 'asset_cash']],
              fields=['account_id', 'balance'])
    codes = [l['account_id'][1].split(' ')[0] for l in ml]
    if any(c in EXCL for c in codes):
        continue
    ref = (s['payment_ref'] or '')
    if ref.lower().startswith('fee for') or 'plan fee' in ref.lower():
        continue
    gbp = round(sum(l['balance'] for l in ml), 2)
    rows.append([s['date'], (s['partner_id'] or [0, ''])[1] or ref.split(' - ')[0][:40], ref, -s['amount'], s['currency_id'][1], gbp, s['journal_id'][1], ''])

wb = Workbook(); ws = wb.active; ws.title = start.strftime('%B %Y')
hdr = ['Date', 'Supplier', 'Bank description', 'Amount', 'Currency', 'Amount GBP', 'Bank account', 'Invoice sent? / What was it for?']
ws.append(hdr)
for c in ws[1]:
    c.font = Font(bold=True, color='FFFFFF'); c.fill = PatternFill('solid', fgColor='1F2A44'); c.alignment = Alignment(vertical='center')
for r in rows:
    ws.append(r)
for row in ws.iter_rows(min_row=2):
    row[3].number_format = '#,##0.00'; row[5].number_format = '#,##0.00'
n = len(rows) + 1
ws.append([]); ws.append(['', '', 'Total', None, '', f'=SUM(F2:F{n})'])
ws.cell(ws.max_row, 3).font = Font(bold=True); ws.cell(ws.max_row, 6).font = Font(bold=True); ws.cell(ws.max_row, 6).number_format = '#,##0.00'
for col, w in zip('ABCDEFGH', [12, 26, 55, 12, 10, 13, 22, 38]):
    ws.column_dimensions[col].width = w
ws.freeze_panes = 'A2'
out = f'/home/user/Elsayedelkassas/bookkeeping/CAPAX_expenses_{y}-{m:02d}.xlsx'
wb.save(out)
print(out, len(rows), 'rows, GBP', round(sum(r[5] for r in rows), 2))
