# Bookkeeping scripts

No API keys in this repo. Set `ODOO_USERNAME` and `ODOO_API_KEY` in the shell.

```bash
python3 bookkeeping/kj_ecommerce_daily_run.py --dry-run
python3 bookkeeping/kj_ecommerce_daily_run.py
python3 bookkeeping/kj_ecommerce_daily_run.py --learn "^Miro" 485 --name "Miro"
python3 bookkeeping/kj_ecommerce_daily_run.py --book 3344 485
python3 bookkeeping/kj_ecommerce_month_expenses.py --month 2026-12
```

The daily run only changes the suspense line of unreconciled bank lines dated after the lock date.
It never changes lock dates or existing bookings.
