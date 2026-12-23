# Bookkeeping scripts

Per client: a rules file and two scripts.

| File | What it does |
|---|---|
| `<client>_rules.json` | Payee rules (regex on payee and bank description, target account), transfer patterns, key accounts, company dates |
| `<client>_daily_run.py` | Books open bank lines: invoices/bills, own transfers and exchanges, known payees. Leaves the rest on suspense. Prints a JSON report |
| `<client>_month_expenses.py` | Excel list of money out for a month, to ask the client for invoices |
| `odoo_rpc.py` | Shared XML-RPC helper |

The API key is never committed. Set `ODOO_API_KEY`, or put the key in
`~/.config/odoo/<client>.key`.

```bash
python3 bookkeeping/adambara_daily_run.py --dry-run
python3 bookkeeping/adambara_daily_run.py
python3 bookkeeping/adambara_month_expenses.py 2026-11 --out nov.xlsx
```

Nothing on or before the lock date is touched, lock dates are never changed,
and existing bookings are never changed.
