#!/usr/bin/env python3
"""Daily bank run for one client (default: OZAP LIMITED).

Usage:
  python3 ozap_daily_run.py            # book and report
  python3 ozap_daily_run.py --dry-run  # only show what would happen

What it does:
  1. Reads every unreconciled bank line after the lock date, in every bank journal.
  2. Matches open bills/invoices (same currency, same amount, partner or reference).
  3. Otherwise books by the rules file, or by a unanimous earlier booking of the same payee.
  4. Pairs internal transfers / currency exchanges on the transfer account.
  5. Leaves new payees, possible double payments and one-sided transfers on suspense.
  6. Checks suspense = open lines and transfer account = 0.
  7. Prints a short Dutch report with the two deadline lines.
It never changes lock dates or lines on or before the lock date.
"""
import sys, os, re, json, datetime as dt, collections, calendar
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from odoo_rpc import connect, load_rules

HERE = os.path.dirname(os.path.abspath(__file__))
RULES = os.path.join(HERE, "ozap_rules.json")
DRY = "--dry-run" in sys.argv
TODAY = dt.date.today()
for a in sys.argv:
    if a.startswith("--today="):
        TODAY = dt.date.fromisoformat(a.split("=", 1)[1])

cfg = load_rules(RULES)
x = connect(cfg)
ACC = {}
def acc(code):
    if code not in ACC:
        r = x("account.account", "search", [["code", "=", code]])
        if not r:
            raise SystemExit("Account %s not found" % code)
        ACC[code] = r[0]
    return ACC[code]

PART = {}
def partner(name):
    if not name:
        return False
    if name not in PART:
        r = x("res.partner", "search", [["name", "=ilike", name]], limit=1)
        PART[name] = r[0] if r else (x("res.partner", "create", {"name": name, "is_company": True}) if not DRY else False)
    return PART[name]

def gbp(v):
    return ("-" if v < 0 else "") + "£" + "{:,.2f}".format(abs(v)).replace(",", "X").replace(".", ",").replace("X", ".")

def money(v, cur):
    sym = {"GBP": "£", "EUR": "€", "USD": "$"}.get(cur, cur + " ")
    return ("-" if v < 0 else "") + sym + "{:,.2f}".format(abs(v)).replace(",", "X").replace(".", ",").replace("X", ".")

comp = x("res.company", "read", [1], ["fiscalyear_lock_date", "currency_id"])[0]
LOCK = comp["fiscalyear_lock_date"] or "1900-01-01"
SUSP = acc(cfg["accounts"]["suspense"])
TRANSFER = acc(cfg["accounts"]["transfer"])
FX = acc(cfg["accounts"]["fx"])
PROTECTED = {acc(c) for c in cfg.get("protected_accounts", [])}
JOURNALS = {j["id"]: j for j in x("account.journal", "search_read", [["type", "=", "bank"]],
                                    fields=["name", "currency_id", "default_account_id"])}
LIQ = {j["default_account_id"][0] for j in JOURNALS.values() if j["default_account_id"]}

def norm(ref):
    s = (ref or "").lower()
    s = re.sub(r"^(to|payment from|money added from|transfer to|card payment to)\s+", "", s)
    s = re.sub(r"[^a-z ]", " ", s)
    toks = [t for t in s.split() if len(t) >= 3 and t not in ("ltd", "limited", "the", "inc", "llc", "bv")]
    return " ".join(toks[:2])

def lines_of(move_id):
    return x("account.move.line", "search_read", [["move_id", "=", move_id]],
             fields=["account_id", "balance", "amount_currency", "currency_id", "partner_id"])

def book(st, account_id, partner_id, label=None):
    """Move the suspense line of a statement line to account_id."""
    if DRY:
        return True
    mid = st["move_id"][0]
    ml = [l for l in lines_of(mid) if l["account_id"][0] == SUSP]
    if not ml:
        return False
    x("account.move", "button_draft", [mid])
    vals = {"account_id": account_id}
    if partner_id:
        vals["partner_id"] = partner_id
    x("account.move.line", "write", [ml[0]["id"]], vals)
    if partner_id:
        x("account.bank.statement.line", "write", [st["id"]], {"partner_id": partner_id})
    x("account.move", "action_post", [mid])
    return ml[0]["id"]

def reconcile(ids):
    try:
        x("account.move.line", "reconcile", ids)
    except Exception as e:
        if "marshal None" not in str(e):
            raise

# ---------------------------------------------------------------- read lines
open_lines = x("account.bank.statement.line", "search_read",
               [["is_reconciled", "=", False], ["date", ">", LOCK], ["journal_id", "in", list(JOURNALS)]],
               fields=["id", "date", "payment_ref", "amount", "journal_id", "partner_id", "move_id",
                       "currency_id", "foreign_currency_id", "amount_currency"], order="date,id")
for l in open_lines:
    l["cur"] = (JOURNALS[l["journal_id"][0]]["currency_id"] or comp["currency_id"])[1]
    sl = [m for m in lines_of(l["move_id"][0]) if m["account_id"][0] in LIQ]
    l["gbp"] = sl[0]["balance"] if sl else l["amount"]

booked, suspense, unusual = [], [], []
done = set()

def rule_for(ref, amount):
    low = (ref or "").lower()
    for pat in cfg.get("ask_always", []):
        if re.search(pat, low):
            return None
    for r in cfg["rules"]:
        if re.search(r["pattern"], low):
            if r.get("sign") == "in" and amount < 0:
                continue
            if r.get("sign") == "out" and amount > 0:
                continue
            return r
    return None

# ------------------------------------------------- 1. possible double payments
dup_ok = cfg.get("duplicates_ok", [])
def is_dup_ok(ref):
    return any(re.search(p, (ref or "").lower()) for p in dup_ok)
for l in open_lines:
    if is_dup_ok(l["payment_ref"]) or abs(l["amount"]) < 5:
        continue
    d0 = (dt.date.fromisoformat(l["date"]) - dt.timedelta(days=3)).isoformat()
    d1 = (dt.date.fromisoformat(l["date"]) + dt.timedelta(days=3)).isoformat()
    key = norm(l["payment_ref"])
    same = x("account.bank.statement.line", "search_read",
             [["journal_id", "=", l["journal_id"][0]], ["amount", "=", l["amount"]], ["date", ">=", d0],
              ["date", "<=", d1], ["id", "!=", l["id"]]], fields=["payment_ref", "date"])
    same = [s for s in same if norm(s["payment_ref"]) == key]
    if same:
        l["dup"] = True
        unusual.append("Mogelijk dubbel betaald: %s, %s op %s en %s." % (
            l["payment_ref"][:40], money(l["amount"], l["cur"]), l["date"], same[0]["date"]))

# ---------------------------------------------- 2. internal transfers / FX
markers = cfg.get("own_account_markers", [])
def is_transfer(l):
    low = (l["payment_ref"] or "").lower()
    return any(m in low for m in markers)
tr = [l for l in open_lines if is_transfer(l) and not l.get("dup")]
for a in tr:
    if a["id"] in done:
        continue
    best = None
    for b in tr:
        if b["id"] in done or b["id"] == a["id"] or b["journal_id"][0] == a["journal_id"][0]:
            continue
        if (a["amount"] > 0) == (b["amount"] > 0):
            continue
        if abs((dt.date.fromisoformat(a["date"]) - dt.date.fromisoformat(b["date"])).days) > 2:
            continue
        diff = abs(abs(a["gbp"]) - abs(b["gbp"]))
        if diff <= max(1.0, 0.03 * abs(a["gbp"])) and (best is None or diff < best[1]):
            best = (b, diff)
    if not best:
        continue
    b = best[0]
    ia = book(a, TRANSFER, False)
    ib = book(b, TRANSFER, False)
    if not DRY:
        res = round(a["gbp"] + b["gbp"], 2)  # bank side sum; transfer side is the opposite
        ids = [ia, ib]
        if abs(res) >= 0.01:
            mv = x("account.move", "create", {
                "move_type": "entry", "date": max(a["date"], b["date"]),
                "ref": "FX difference transfer %s / %s" % (a["payment_ref"][:30], b["payment_ref"][:30]),
                "line_ids": [(0, 0, {"account_id": TRANSFER, "debit": res if res > 0 else 0, "credit": -res if res < 0 else 0, "name": "Transfer FX"}),
                             (0, 0, {"account_id": FX, "debit": -res if res < 0 else 0, "credit": res if res > 0 else 0, "name": "Transfer FX"})]})
            x("account.move", "action_post", [mv])
            ids.append(x("account.move.line", "search", [["move_id", "=", mv], ["account_id", "=", TRANSFER]])[0])
        reconcile(ids)
    done.update([a["id"], b["id"]])
    booked.append(("Interne overboeking", a["payment_ref"][:35] + " / " + b["payment_ref"][:35], a["gbp"], a["cur"], a["amount"]))
for l in tr:
    if l["id"] not in done:
        l["why"] = "overboeking zonder tegenboeking"

# ---------------------------------------------- 3. bills / invoices, rules, precedent
open_docs = x("account.move", "search_read",
              [["move_type", "in", ["in_invoice", "out_invoice", "in_refund", "out_refund"]],
               ["state", "=", "posted"], ["payment_state", "in", ["not_paid", "partial"]]],
              fields=["id", "name", "ref", "partner_id", "amount_residual", "currency_id", "move_type"])

def precedent(l):
    key = norm(l["payment_ref"])
    if not key:
        return None
    toks = key.split()
    pat = "%".join(toks)
    prev = x("account.bank.statement.line", "search_read",
             [["is_reconciled", "=", True], ["payment_ref", "ilike", pat], ["id", "!=", l["id"]]],
             fields=["move_id", "partner_id", "amount", "payment_ref"], limit=40, order="date desc")
    prev = [p for p in prev if norm(p["payment_ref"]) == key and (p["amount"] > 0) == (l["amount"] > 0)]
    if not prev:
        return None
    accs, parts = collections.Counter(), collections.Counter()
    for p in prev:
        for m in lines_of(p["move_id"][0]):
            if m["account_id"][0] in LIQ:
                continue
            a = m["account_id"][0]
            if a == acc(cfg["accounts"]["payable"]) and m["partner_id"]:
                # paid through a bill: use the expense account on that partner's bills
                bl = x("account.move.line", "search_read",
                       [["partner_id", "=", m["partner_id"][0]], ["move_id.move_type", "=", "in_invoice"],
                        ["display_type", "=", "product"]], fields=["account_id"], limit=20)
                for b in bl:
                    accs[b["account_id"][0]] += 1
            else:
                accs[a] += 1
            if m["partner_id"]:
                parts[m["partner_id"][0]] += 1
    if len(accs) != 1:
        return None
    a = next(iter(accs))
    if a in PROTECTED:
        return None
    return a, (parts.most_common(1)[0][0] if parts else False)

for l in open_lines:
    if l["id"] in done or l.get("dup") or is_transfer(l):
        continue
    ref = l["payment_ref"] or ""
    # a) open bill/invoice in the same currency
    cand = [d for d in open_docs if d["currency_id"][1] == l["cur"]
            and abs(d["amount_residual"] - abs(l["amount"])) < 0.005
            and ((d["move_type"] in ("in_invoice", "out_refund")) == (l["amount"] < 0))]
    strong = [d for d in cand if (d["ref"] and d["ref"].lower() in ref.lower())
              or (d["partner_id"] and norm(d["partner_id"][1]).split()[:1] == norm(ref).split()[:1])]
    if len(strong) == 1:
        d = strong[0]
        is_vendor = d["move_type"].startswith("in_")
        ctrl = acc(cfg["accounts"]["payable"]) if is_vendor else x("account.move.line", "search_read",
               [["move_id", "=", d["id"]], ["account_id.account_type", "=", "asset_receivable"]], fields=["account_id"])[0]["account_id"][0]
        nid = book(l, ctrl, d["partner_id"][0])
        if not DRY:
            dl = x("account.move.line", "search", [["move_id", "=", d["id"]], ["account_id", "=", ctrl], ["reconciled", "=", False]])
            reconcile([nid] + dl)
        open_docs.remove(d)
        done.add(l["id"])
        booked.append(("Factuur %s" % (d["ref"] or d["name"]), ref[:45], l["gbp"], l["cur"], l["amount"]))
        continue
    # b) rules file
    r = rule_for(ref, l["amount"])
    if r:
        book(l, acc(r["account"]), partner(r.get("partner")))
        done.add(l["id"])
        booked.append((r["account"], ref[:45], l["gbp"], l["cur"], l["amount"]))
        continue
    # c) earlier booking of the same payee
    p = precedent(l)
    if p:
        code = x("account.account", "read", [p[0]], ["code"])[0]["code"]
        book(l, p[0], p[1])
        done.add(l["id"])
        booked.append((code, ref[:45], l["gbp"], l["cur"], l["amount"]))
        continue

# ---------------------------------------------- what stays on suspense
for l in open_lines:
    if l["id"] in done:
        continue
    why = "dubbel?" if l.get("dup") else l.get("why", "nieuwe betaler")
    suspense.append((l["date"], l["payment_ref"] or "", l["amount"], l["cur"], l["gbp"], why))
    if abs(l["gbp"]) >= cfg.get("large_amount_gbp", 2500):
        unusual.append("Groot bedrag: %s, %s (%s)." % (l["payment_ref"][:40], gbp(l["gbp"]), l["date"]))
for b in booked:
    if abs(b[2]) >= cfg.get("large_amount_gbp", 2500) and not b[1].lower().startswith(("payment from stripe", "money added from stripe")):
        unusual.append("Groot bedrag geboekt: %s, %s." % (b[1][:40], gbp(b[2])))

# ---------------------------------------------- checks
def bal(a, extra=None):
    dom = [["account_id", "=", a], ["parent_state", "=", "posted"]] + (extra or [])
    return round(sum(m["balance"] for m in x("account.move.line", "search_read", dom, fields=["balance"])), 2)
still = x("account.bank.statement.line", "search_read", [["is_reconciled", "=", False]], fields=["move_id"])
susp_open = 0.0
for s in still:
    susp_open += sum(m["balance"] for m in lines_of(s["move_id"][0]) if m["account_id"][0] == SUSP)
checks = {
    "suspense": bal(SUSP),
    "suspense_open_lines": round(susp_open, 2),
    "transfer": bal(TRANSFER),
}
ok = abs(checks["suspense"] - checks["suspense_open_lines"]) < 0.01 and abs(checks["transfer"]) < 0.01

# ---------------------------------------------- deadlines
def add_years(d, n):
    try:
        return d.replace(year=d.year + n)
    except ValueError:
        return d.replace(year=d.year + n, day=28)
inc = dt.date.fromisoformat(cfg["company"]["incorporation_date"])
fa_end = dt.date.fromisoformat(cfg["company"]["first_accounts_period"][1])
cs = [add_years(inc, n) + dt.timedelta(days=14) for n in range(1, 40)]
ct_ends = []
if add_years(inc, 1) - dt.timedelta(days=1) < fa_end:
    ct_ends.append(add_years(inc, 1) - dt.timedelta(days=1))
ct_ends += [add_years(fa_end, n) for n in range(0, 40)]
ct = [add_years(e, 1) for e in ct_ends]
nx = lambda L: next(d for d in sorted(L) if d >= TODAY)
cs_d, ct_d = nx(cs), nx(ct)

# ---------------------------------------------- report (Dutch)
out = []
title = "OZAP dagrun %s%s" % (TODAY.strftime("%d-%m-%Y"), " (proef, niets geboekt)" if DRY else "")
if not booked and not suspense and not unusual:
    out.append("**%s:** niets nieuw." % title)
else:
    out.append("**%s**" % title)
    out.append("")
    out.append("Geboekt:")
    if booked:
        grp = collections.OrderedDict()
        for b in booked:
            k = (b[0], norm(b[1]) or b[1])
            g = grp.setdefault(k, [0, 0.0, b[1]])
            g[0] += 1; g[1] += b[2]
        for (a, _), (n, tot, ref) in grp.items():
            out.append("- %s%s: %s, %s." % (ref[:40], " (%dx)" % n if n > 1 else "", gbp(tot), a))
    else:
        out.append("- Niets.")
    out.append("")
    out.append("Op suspense:")
    if suspense:
        for d, ref, amt, cur, g, why in suspense:
            extra = "" if cur == "GBP" else " (%s)" % gbp(g)
            out.append("- %s, %s, %s%s. %s" % (ref[:45], dt.date.fromisoformat(d).strftime("%d-%m-%Y"),
                                                money(amt, cur), extra, "Wat is dit?" if why == "nieuwe betaler" else why.capitalize() + "."))
    else:
        out.append("- Niets.")
    out.append("")
    out.append("Opvallend: " + (" ".join(unusual) if unusual else "niets."))
    out.append("")
    out.append("Controle %s. Suspense %s, gelijk aan open regels %s. Funds in Transit %s." % (
        "goed" if ok else "NIET GOED", gbp(checks["suspense"]), gbp(checks["suspense_open_lines"]), gbp(checks["transfer"])))
out.append("")
out.append("* Confirmation statement: %s (%d dagen)" % (cs_d.strftime("%d-%m-%Y"), (cs_d - TODAY).days))
out.append("* CT600: %s (%d dagen)" % (ct_d.strftime("%d-%m-%Y"), (ct_d - TODAY).days))
print("\n".join(out))

# first working day of the month -> signal for the monthly step
first_wd = next(TODAY.replace(day=d) for d in range(1, 8) if TODAY.replace(day=d).weekday() < 5)
if TODAY == first_wd:
    print("\nMONTHLY_DUE")
json.dump({"booked": len(booked), "suspense": len(suspense), "checks": checks, "ok": ok},
          open(os.path.join(HERE, ".last_run.json"), "w"))
