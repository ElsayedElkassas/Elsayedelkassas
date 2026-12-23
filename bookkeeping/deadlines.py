"""UK filing deadlines from incorporation date and accounts year end."""
import calendar
from datetime import date, timedelta


def add_months(d, n):
    y, m = divmod(d.month - 1 + n, 12)
    y += d.year
    m += 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def confirmation_statement(inc, today):
    # Statement date = day before each anniversary (as Companies House shows), due 14 days later.
    n = 1
    while True:
        ann = date(inc.year + n, inc.month, min(inc.day, calendar.monthrange(inc.year + n, inc.month)[1]))
        due = ann - timedelta(days=1) + timedelta(days=14)
        if due >= today:
            return due
        n += 1


def ct_periods(inc, first_accounts_end, ye_day, ye_month, count=6):
    """Corporation Tax periods: never longer than 12 months."""
    periods = []
    start = inc
    acc_end = first_accounts_end
    while len(periods) < count:
        if start.month == 2 and start.day == 29:
            max_end = date(start.year + 1, 2, 28)
        else:
            max_end = add_months(start, 12) - timedelta(days=1)
        end = min(max_end, acc_end)
        periods.append((start, end))
        start = end + timedelta(days=1)
        if end == acc_end:
            y = acc_end.year + 1
            acc_end = date(y, ye_month, min(ye_day, calendar.monthrange(y, ye_month)[1]))
    return periods


def ct600(inc, first_accounts_end, ye_day, ye_month, today):
    for _, end in ct_periods(inc, first_accounts_end, ye_day, ye_month):
        due = add_months(end, 12)
        if due >= today:
            return due


def deadlines(cfg, today=None):
    today = today or date.today()
    c = cfg["company"]
    inc = date.fromisoformat(c["incorporation_date"])
    fae = date.fromisoformat(c["first_accounts_end"])
    d, m = (int(v) for v in c["year_end_day_month"].split("-"))
    cs = confirmation_statement(inc, today)
    ct = ct600(inc, fae, d, m, today)
    return {
        "confirmation_statement": (cs.isoformat(), (cs - today).days),
        "ct600": (ct.isoformat(), (ct - today).days),
    }
