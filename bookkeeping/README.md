# Bookkeeping scripts

Per client: a rules file and two scripts. No API keys in this repo: set `ODOO_API_KEY` in the shell.

| File | What it does |
|---|---|
| `odoo_books.py` | Shared helpers: Odoo JSON-RPC client, rules matching, statutory deadlines |
| `chevanti_rules.json` | Company facts, key accounts, transfer patterns and payee rules for CHEVANTI LTD |
| `chevanti_daily_run.py` | Books open bank lines after the lock date: invoices/bills, internal transfers and FX, payee rules. Leaves the rest on suspense and prints a Dutch report |
| `chevanti_month_expenses.py` | Excel list of money out for a month (no bank fees, transfers, FX or director's loan) |

```bash
export ODOO_API_KEY=...
python3 bookkeeping/chevanti_daily_run.py --dry-run
python3 bookkeeping/chevanti_daily_run.py
python3 bookkeeping/chevanti_daily_run.py --learn "^Luxer" 485 --direction out --name "Luxer"
python3 bookkeeping/chevanti_month_expenses.py --month 2026-12
```

Safety: the daily run only changes the suspense line of unreconciled bank lines dated after the lock date. It never changes lock dates or reconciled entries.
