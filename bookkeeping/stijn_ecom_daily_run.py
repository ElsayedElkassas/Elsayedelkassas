#!/usr/bin/env python3
"""Daily bank booking run for STIJN E-COM LTD.

Dry run by default. Use --apply to book.

Order per open bank line (only lines dated after the lock date):
  1. Bank fee lines ("Fee for ...") via the rules.
  2. Transfers between own accounts / currency exchanges: both sides on the
     transfer account, matched on GBP value, small difference to exchange
     gains/losses, then reconciled. Missing other side -> suspense.
  3. Open bill/invoice that clearly matches (same currency amount and
     partner or reference) -> reconcile.
  4. Payee rule from <client>_rules.json.
  5. Precedent: same payee booked before on one single account.
  6. Otherwise: stays on the Bank Suspense Account and is reported.
Possible double payments always stay on suspense.
Existing bookings and lock dates are never changed.

Output: a JSON report on stdout (or --out file) used for the Dutch report.
"""
import argparse
import json
import re
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from odoo_conn import Odoo, load_rules  # noqa: E402
from deadlines import deadlines  # noqa: E402

CLIENT = "stijn_ecom"


def norm(label):
    s = (label or "").lower()
    s = re.sub(r"\s+-\s+stijn gelderland.*$", "", s)
    s = re.sub(r"\s+-\s+[\d.,]+\s+[a-z]{3}\b.*$", "", s)
    s = re.sub(r"facebk \*\w+", "facebk", s)
    s = re.sub(r"whop / [\w-]+|\d+//\d+//whop", "whop", s)
    s = re.sub(r"\b\d{1,2}-\d{1,2}-\d{4}\b", "", s)
    s = re.sub(r"[a-z]*\d[\w/-]*", "", s)
    return re.sub(r"\s+", " ", s).strip(" -|")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--out")
    ap.add_argument("--replay", nargs=2, metavar=("FROM", "TO"),
                    help="test only: dry run over already booked lines in this date range")
    a = ap.parse_args()
    if a.replay and a.apply:
        raise SystemExit("--replay is dry run only")

    cfg = load_rules(CLIENT)
    od = Odoo(CLIENT, cfg)
    x = od.x
    A = cfg["accounts"]
    SUSP, TRANSIT, EXCH = od.acc(A["suspense"]), od.acc(A["transfer"]), od.acc(A["exchange"])
    gbp_id = x("res.currency", "search", [[("name", "=", "GBP")]])[0]
    lock = od.lock_date()

    journals = {j["id"]: j for j in x("account.journal", "search_read", [[("type", "in", ["bank", "cash"])]],
                                       {"fields": ["name", "code", "currency_id", "default_account_id"]})}
    liq_accounts = {j["default_account_id"][0] for j in journals.values() if j["default_account_id"]}
    fields = ["date", "amount", "payment_ref", "partner_id", "journal_id", "move_id",
              "foreign_currency_id", "amount_currency", "is_reconciled", "currency_id"]
    dom = [("is_reconciled", "=", False), ("date", ">", lock), ("journal_id", "in", list(journals))]
    if a.replay:
        dom = [("date", ">=", a.replay[0]), ("date", "<=", a.replay[1]), ("journal_id", "in", list(journals))]
    open_lines = x("account.bank.statement.line", "search_read", [dom], {"fields": fields, "order": "date,id"})

    def move_lines(move_ids):
        res = defaultdict(list)
        if move_ids:
            for ml in x("account.move.line", "search_read", [[("move_id", "in", list(move_ids))]],
                        {"fields": ["move_id", "account_id", "balance", "amount_currency", "currency_id", "partner_id",
                                    "reconciled"]}):
                res[ml["move_id"][0]].append(ml)
        return res

    mls = move_lines({l["move_id"][0] for l in open_lines})

    def liq_line(l):
        return next(m for m in mls[l["move_id"][0]] if m["account_id"][0] in liq_accounts)

    def susp_lines(l):
        if a.replay:
            return [m for m in mls[l["move_id"][0]] if m["account_id"][0] not in liq_accounts][:1]
        return [m for m in mls[l["move_id"][0]] if m["account_id"][0] == SUSP]

    def actual(l):
        return ", ".join(sorted({m["account_id"][1] for m in mls[l["move_id"][0]] if m["account_id"][0] not in liq_accounts}))

    def gbp(l):
        return round(liq_line(l)["balance"], 2)

    def line_ccy(l):
        j = journals[l["journal_id"][0]]
        return j["currency_id"][1] if j["currency_id"] else "GBP"

    def exact_gbp(l):
        if line_ccy(l) == "GBP":
            return l["amount"]
        if l["foreign_currency_id"] and l["foreign_currency_id"][1] == "GBP":
            return l["amount_currency"] * (1 if (l["amount_currency"] > 0) == (l["amount"] > 0) else -1)
        return None

    # ---------- history (precedents) ----------
    hdom = [("is_reconciled", "=", True)] + ([("date", "<", a.replay[0])] if a.replay else [])
    hist = x("account.bank.statement.line", "search_read", [hdom],
             {"fields": ["date", "amount", "payment_ref", "journal_id", "move_id"]})
    hml = move_lines({h["move_id"][0] for h in hist})
    skip_acc = liq_accounts | {SUSP, TRANSIT}
    precedent = defaultdict(lambda: defaultdict(int))
    for h in hist:
        accs = {m["account_id"][0] for m in hml[h["move_id"][0]] if m["account_id"][0] not in liq_accounts}
        if len(accs) == 1 and not accs & skip_acc:
            precedent[(norm(h["payment_ref"]), h["amount"] > 0)][accs.pop()] += 1

    acc_names = {}

    def acc_name(aid):
        if aid not in acc_names:
            r = x("account.account", "read", [[aid]], {"fields": ["code", "name"]})[0]
            acc_names[aid] = f"{r['code']} {r['name']}"
        return acc_names[aid]

    # ---------- open bills / invoices ----------
    open_docs = x("account.move", "search_read",
                  [[("state", "=", "posted"), ("move_type", "in", ["in_invoice", "in_refund", "out_invoice", "out_refund"]),
                    ("payment_state", "in", ["not_paid", "partial"])]],
                  {"fields": ["name", "ref", "partner_id", "move_type", "amount_residual", "currency_id"]})
    docs_by_partner = defaultdict(list)
    for d in open_docs:
        if d["partner_id"]:
            docs_by_partner[d["partner_id"][0]].append(d)

    report = {"date": date.today().isoformat(), "lock_date": lock, "applied": a.apply,
              "booked": [], "suspense": [], "unusual": [], "errors": []}

    def info(l):
        return {"id": l["id"], "date": l["date"], "journal": l["journal_id"][1], "label": l["payment_ref"],
                "amount": l["amount"], "currency": line_ccy(l), "gbp": gbp(l),
                **({"actual": actual(l)} if a.replay else {})}

    def to_suspense(l, reason):
        report["suspense"].append({**info(l), "reason": reason})

    def book_account(l, account_id, partner_id, how):
        s = susp_lines(l)
        if len(s) != 1:
            return to_suspense(l, "unexpected entry layout, check manually")
        if a.apply:
            if partner_id and not l["partner_id"]:
                x("account.bank.statement.line", "write", [[l["id"]], {"partner_id": partner_id}])
                s = [m for m in x("account.move.line", "search_read", [[("move_id", "=", l["move_id"][0]), ("account_id", "=", SUSP)]], {"fields": ["id"]})]
            x("account.move.line", "write", [[s[0]["id"]], {"account_id": account_id}])
        report["booked"].append({**info(l), "account": acc_name(account_id), "how": how})

    done = set()

    # ---------- 1. fee rules first ----------
    rules = cfg["rules"]
    pid_cache = {}

    def rule_for(l):
        lab = (l["payment_ref"] or "").lower()
        d = "in" if l["amount"] > 0 else "out"
        for r in rules:
            if r["match"] in lab and r.get("direction") in (None, d):
                return r
        return None

    def partner_id(name):
        if name not in pid_cache:
            pid_cache[name] = od.partner(name)
        return pid_cache[name]

    # ---------- 2. transfers ----------
    pats = cfg["transfer_patterns"]
    tr = [l for l in open_lines if any(p in (l["payment_ref"] or "").lower() for p in pats)
          and not (l["payment_ref"] or "").lower().startswith("fee for")]
    used = set()
    for l1 in tr:
        if l1["id"] in used:
            continue
        best = None
        for l2 in tr:
            if l2["id"] in used or l2["id"] == l1["id"] or l2["journal_id"][0] == l1["journal_id"][0]:
                continue
            if (l1["amount"] > 0) == (l2["amount"] > 0):
                continue
            if abs((date.fromisoformat(l1["date"]) - date.fromisoformat(l2["date"])).days) > cfg["transfer_max_days"]:
                continue
            g1, g2 = abs(exact_gbp(l1) or gbp(l1)), abs(exact_gbp(l2) or gbp(l2))
            diff = abs(g1 - g2)
            if diff <= max(cfg["transfer_tolerance_gbp"], max(g1, g2) * cfg["transfer_tolerance_pct"] / 100):
                if not best or diff < best[1]:
                    best = (l2, diff)
        if not best:
            continue
        l2 = best[0]
        used |= {l1["id"], l2["id"]}
        # A = side whose GBP value is exact (or the GBP journal side); B gets the difference
        A_, B_ = (l1, l2) if exact_gbp(l1) is not None else (l2, l1)
        exact = exact_gbp(A_)
        sA, sB = susp_lines(A_), susp_lines(B_)
        if len(sA) != 1 or len(sB) != 1:
            for l in (A_, B_):
                to_suspense(l, "transfer pair found but entry layout unexpected")
            done |= {A_["id"], B_["id"]}
            continue
        # transit amount = exact GBP value given by the bank, else Odoo's GBP value of side A
        tA = round(-exact, 2) if exact is not None else round(sA[0]["balance"], 2)
        tB = -tA
        exch = round(sB[0]["balance"] - tB, 2)
        extra_A = round(sA[0]["balance"] - tA, 2)
        try:
            if a.apply:
                cmds_A = [(1, sA[0]["id"], {"account_id": TRANSIT, "balance": tA})]
                if abs(extra_A) >= 0.005:
                    cmds_A.append((0, 0, {"account_id": EXCH, "balance": extra_A, "amount_currency": extra_A,
                                          "currency_id": gbp_id, "name": "Exchange difference"}))
                cmds_B = [(1, sB[0]["id"], {"account_id": TRANSIT, "balance": tB})]
                if abs(exch) >= 0.005:
                    cmds_B.append((0, 0, {"account_id": EXCH, "balance": exch, "amount_currency": exch,
                                          "currency_id": gbp_id, "name": "Exchange difference"}))
                x("account.move", "write", [[B_["move_id"][0]], {"line_ids": cmds_B}])
                x("account.move", "write", [[A_["move_id"][0]], {"line_ids": cmds_A}])
                tl = x("account.move.line", "search", [[("move_id", "in", [A_["move_id"][0], B_["move_id"][0]]),
                                                        ("account_id", "=", TRANSIT)]])
                x("account.move.line", "reconcile", [tl])
            for l in (A_, B_):
                report["booked"].append({**info(l), "account": acc_name(TRANSIT),
                                         "how": f"transfer pair ({A_['journal_id'][1]} / {B_['journal_id'][1]}), "
                                                f"exchange difference GBP {round(exch + extra_A, 2)}"})
        except Exception as e:  # leave both on suspense
            report["errors"].append(f"transfer {A_['id']}/{B_['id']}: {str(e)[-300:]}")
            for l in (A_, B_):
                to_suspense(l, "transfer pair found, booking failed")
        done |= {A_["id"], B_["id"]}
    for l in tr:
        if l["id"] not in done:
            to_suspense(l, "transfer/exchange: other side missing")
            done.add(l["id"])

    # ---------- duplicates ----------
    recent = x("account.bank.statement.line", "search_read",
               [[("date", ">", lock), ("journal_id", "in", list(journals))]],
               {"fields": ["date", "amount", "payment_ref", "journal_id"], "order": "date,id"})

    def duplicate_of(l, key):
        d0 = date.fromisoformat(l["date"])
        for o in recent:
            if o["id"] == l["id"] or (o["date"], o["id"]) > (l["date"], l["id"]):
                continue
            if o["journal_id"][0] != l["journal_id"][0] or abs(o["amount"] - l["amount"]) > 0.001:
                continue
            if abs((d0 - date.fromisoformat(o["date"])).days) > cfg["duplicate_window_days"]:
                continue
            if key(o):
                return o
        return None

    # ---------- 3-6 per line ----------
    for l in open_lines:
        if l["id"] in done:
            continue
        lab = (l["payment_ref"] or "").lower()
        r = rule_for(l)
        if abs(gbp(l)) >= cfg["large_amount_gbp"]:
            report["unusual"].append({**info(l), "note": "large amount"})

        # open bill / invoice
        ccy = l["foreign_currency_id"][1] if l["foreign_currency_id"] else line_ccy(l)
        amt = abs(l["amount_currency"] if l["foreign_currency_id"] else l["amount"])
        want = ["in_invoice", "out_refund"] if l["amount"] < 0 else ["out_invoice", "in_refund"]
        rp = partner_id(r["partner"]) if r and r.get("partner") else None
        lp = l["partner_id"][0] if l["partner_id"] else rp
        cands = []
        for d in open_docs:
            if d["move_type"] not in want or d["currency_id"][1] != ccy or abs(d["amount_residual"] - amt) > 0.01:
                continue
            refs = [s.lower() for s in (d["name"], d["ref"]) if s and len(s) >= 4]
            pname = (d["partner_id"][1] if d["partner_id"] else "").lower().split(" ")[0]
            if (lp and d["partner_id"] and d["partner_id"][0] == lp) or any(s in lab for s in refs) \
                    or (len(pname) >= 4 and pname in lab):
                cands.append(d)
        if len(cands) == 1:
            d = cands[0]
            pl = x("account.move.line", "search_read", [[("move_id", "=", d["id"]), ("reconciled", "=", False),
                                                          ("account_id.account_type", "in", ["liability_payable", "asset_receivable"])]],
                   {"fields": ["account_id", "partner_id"]})
            s = susp_lines(l)
            if len(pl) == 1 and len(s) == 1:
                if a.apply:
                    if not l["partner_id"] and d["partner_id"]:
                        x("account.bank.statement.line", "write", [[l["id"]], {"partner_id": d["partner_id"][0]}])
                    s = x("account.move.line", "search", [[("move_id", "=", l["move_id"][0]), ("account_id", "=", SUSP)]])
                    x("account.move.line", "write", [s, {"account_id": pl[0]["account_id"][0],
                                                          "partner_id": d["partner_id"][0]}])
                    x("account.move.line", "reconcile", [[s[0], pl[0]["id"]]])
                open_docs.remove(d)
                report["booked"].append({**info(l), "account": pl[0]["account_id"][1], "how": f"matched with {d['name']}"})
                continue
        if lp and any(d["move_type"] in want for d in docs_by_partner.get(lp, [])):
            to_suspense(l, "open bill/invoice of same partner, amount differs")
            continue

        if r:
            if not r.get("allow_same_amount"):
                dup = duplicate_of(l, lambda o: r["match"] in (o["payment_ref"] or "").lower())
                if dup:
                    to_suspense(l, f"possible double payment of {dup['date']} ({dup['payment_ref']})")
                    report["unusual"].append({**info(l), "note": f"possible duplicate of line {dup['id']} on {dup['date']}"})
                    continue
            book_account(l, od.acc(r["account"]), rp, f"rule '{r['match']}'")
            continue

        p = precedent.get((norm(l["payment_ref"]), l["amount"] > 0))
        if p and len(p) == 1:
            acc_id = next(iter(p))
            dup = duplicate_of(l, lambda o: norm(o["payment_ref"]) == norm(l["payment_ref"]))
            if dup:
                to_suspense(l, f"possible double payment of {dup['date']} ({dup['payment_ref']})")
                report["unusual"].append({**info(l), "note": f"possible duplicate of line {dup['id']} on {dup['date']}"})
                continue
            book_account(l, acc_id, None, f"precedent ({p[acc_id]}x '{norm(l['payment_ref'])}')")
            continue
        to_suspense(l, "new payee / no clear precedent" if not p else f"precedent unclear: {', '.join(acc_name(k) for k in p)}")

    # ---------- checks ----------
    def bal(acc_id):
        return round(sum(m["balance"] for m in x("account.move.line", "search_read",
                                                    [[("account_id", "=", acc_id), ("parent_state", "=", "posted")]],
                                                    {"fields": ["balance"]})), 2)

    still_open = x("account.bank.statement.line", "search_read", [[("is_reconciled", "=", False)]], {"fields": ["move_id"]})
    om = move_lines({s["move_id"][0] for s in still_open})
    susp_open = round(sum(m["balance"] for v in om.values() for m in v if m["account_id"][0] == SUSP), 2)
    booked_ids = [b["id"] for b in report["booked"]]
    not_rec = []
    if a.apply and booked_ids:
        not_rec = [r["id"] for r in x("account.bank.statement.line", "read", [booked_ids], {"fields": ["is_reconciled"]})
                   if not r["is_reconciled"]]
    report["checks"] = {
        "booked_not_reconciled": not_rec,
        "suspense_balance": bal(SUSP),
        "suspense_of_open_lines": susp_open,
        "suspense_ok": abs(bal(SUSP) - susp_open) < 0.01,
        "transfer_balance": bal(TRANSIT),
        "transfer_ok": abs(bal(TRANSIT)) < 0.01,
        "open_lines_total": len(still_open),
    }
    dl = deadlines(cfg)
    report["deadlines"] = dl
    out = json.dumps(report, indent=1, ensure_ascii=False)
    if a.out:
        Path(a.out).write_text(out)
    print(out)


if __name__ == "__main__":
    main()
