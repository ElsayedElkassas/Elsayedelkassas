# Bookkeeping scripts

Daily and monthly scripts for client Odoo databases. Credentials come from
environment variables (see `odoo_rpc.py`); no keys are stored in this repo.

| File | Purpose |
|---|---|
| `odoo_rpc.py` | JSON-RPC helper (reads `ODOO_URL`, `ODOO_DB`, `ODOO_USERNAME`, `ODOO_API_KEY`, optional `ODOO_CA_BUNDLE`) |
| `coutiful_rules.json` | Payee rules, key accounts, tolerances and fiscal dates |
| `coutiful_daily_run.py` | Books open bank lines: transfers, bill matches, rules, precedent. Dry run unless `--apply` |
| `coutiful_month_expenses.py` | Excel list of money out for a month (default: previous month) |

```bash
python3 bookkeeping/coutiful_daily_run.py            # dry run, JSON report
python3 bookkeeping/coutiful_daily_run.py --apply    # book
python3 bookkeeping/coutiful_month_expenses.py 2026-11
```

Excel output goes to `bookkeeping/output/` (git-ignored).
