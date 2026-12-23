"""Daily bank booking run for CAPAX LTD (Odoo). Prints a JSON summary.
Usage: python3 daily_run.py [--dry]
Connection helper (with key) lives in the session scratchpad: odoo.py
"""
import sys, json, re, datetime
sys.path.insert(0, '/tmp/claude-0/s/401597780438/scratchpad')
from odoo import call

DRY = '--dry' in sys.argv
R = json.load(open('/home/user/Elsayedelkassas/bookkeeping/capax_rules.json'))
SUSP, FIT = R['accounts']['suspense']['id'], R['accounts']['transfer']['id']
LARGE_GBP = 1000

def lock_date():
    c = call('res.company', 'read', [1], fields=['fiscalyear_lock_date', 'hard_lock_date'])[0]
    return max(d for d in [c['fiscalyear_lock_date'] or '0001-01-01', c['hard_lock_date'] or '0001-01-01'])

def move_lines(mid):
    return call('account.move.line', 'search_read', [['move_id', '=', mid]],
                fields=['id', 'account_id', 'balance', 'amount_currency', 'currency_id', 'partner_id'])

def set_counterpart(st, account_id, partner_id=None):
    """Replace the suspense line of a statement line's move with account_id. Returns the new line id."""
    mid = st['move_id'][0]
    sus = [l for l in move_lines(mid) if l['account_id'][0] == SUSP]
    if len(sus) != 1:
        raise RuntimeError('unexpected move layout %s' % st['id'])
    if DRY:
        return sus[0]['id']
    vals = {'account_id': account_id}
    if partner_id:
        vals['partner_id'] = partner_id
    call('account.move', 'button_draft', [mid])
    call('account.move', 'write', [mid], {'line_ids': [[1, sus[0]['id'], vals]]})
    call('account.move', 'action_post', [mid])
    return sus[0]['id']

def reconcile(ids):
    if DRY: return
    try:
        call('account.move.line', 'reconcile', ids)
    except Exception as e:
        if 'cannot marshal None' not in str(e):
            raise

def gbp_value(st):
    sus = [l for l in move_lines(st['move_id'][0]) if l['account_id'][0] == SUSP]
    return round(-sum(l['balance'] for l in sus), 2)

def ref_key(ref):
    r = (ref or '').lower()
    r = re.split(r'\s(?:fee-)?transfer-\d+|\s\|', r)[0]
    return r.strip()

def main():
    LOCK = lock_date()
    lines = call('account.bank.statement.line', 'search_read',
                 [['is_reconciled', '=', False], ['date', '>', LOCK]],
                 fields=['id', 'date', 'journal_id', 'amount', 'currency_id', 'payment_ref', 'partner_id', 'move_id', 'foreign_currency_id', 'amount_currency'],
                 order='date,id')
    for l in lines:
        l['gbp'] = gbp_value(l)
    booked, held, notes = [], [], []
    done = set()

    # 1. open posted invoices / bills
    for l in lines:
        dom = [['state', '=', 'posted'], ['payment_state', 'in', ['not_paid', 'partial']],
               ['move_type', 'in', ['out_invoice', 'in_invoice', 'out_refund', 'in_refund']],
               ['currency_id', '=', l['currency_id'][0]]]
        cands = call('account.move', 'search_read', dom, fields=['id', 'name', 'ref', 'partner_id', 'amount_residual_signed', 'amount_residual', 'move_type'])
        ref = (l['payment_ref'] or '').lower()
        m = [c for c in cands if abs(c['amount_residual'] - abs(l['amount'])) < 0.005 and
             ((l['amount'] > 0) == (c['move_type'] in ('out_invoice', 'in_refund'))) and
             ((l['partner_id'] and c['partner_id'] and l['partner_id'][0] == c['partner_id'][0]) or
              (c['ref'] and c['ref'].lower() in ref) or (c['name'].lower() in ref))]
        if len(m) == 1:
            inv = m[0]
            pl = call('account.move.line', 'search_read', [['move_id', '=', inv['id']], ['account_id.account_type', 'in', ['asset_receivable', 'liability_payable']], ['reconciled', '=', False]], fields=['id', 'account_id', 'partner_id'])
            if len(pl) == 1:
                nid = set_counterpart(l, pl[0]['account_id'][0], pl[0]['partner_id'] and pl[0]['partner_id'][0])
                reconcile([nid, pl[0]['id']])
                booked.append(dict(id=l['id'], date=l['date'], amount=l['amount'], cur=l['currency_id'][1], gbp=l['gbp'], ref=l['payment_ref'], to='match ' + inv['name']))
                done.add(l['id'])

    # 2. internal transfers / exchanges
    tp = R['transfer_patterns']
    tr = [l for l in lines if l['id'] not in done and any(p in (l['payment_ref'] or '').lower() for p in tp)]
    used = set()
    for a in tr:
        if a['id'] in used: continue
        d0 = datetime.date.fromisoformat(a['date'])
        best = None
        for b in tr:
            if b['id'] in used or b['id'] == a['id'] or b['journal_id'][0] == a['journal_id'][0]: continue
            if (a['amount'] > 0) == (b['amount'] > 0): continue
            if abs((datetime.date.fromisoformat(b['date']) - d0).days) > 3: continue
            # exact counter amount given by the bank
            exact = (a['foreign_currency_id'] and abs(abs(a['amount_currency']) - abs(b['amount'])) < 0.005) or \
                    (b['foreign_currency_id'] and abs(abs(b['amount_currency']) - abs(a['amount'])) < 0.005)
            diff = abs(abs(a['gbp']) - abs(b['gbp']))
            if exact or diff <= max(0.02 * abs(a['gbp']), 1.0):
                best = b; break
        if best:
            ia = set_counterpart(a, FIT); ib = set_counterpart(best, FIT)
            reconcile([ia, ib])
            used |= {a['id'], best['id']}
            for x in (a, best):
                booked.append(dict(id=x['id'], date=x['date'], amount=x['amount'], cur=x['currency_id'][1], gbp=x['gbp'], ref=x['payment_ref'], to='122001 Funds in Transit'))
                done.add(x['id'])
        else:
            held.append(dict(id=a['id'], date=a['date'], amount=a['amount'], cur=a['currency_id'][1], gbp=a['gbp'], ref=a['payment_ref'], why='transfer, other side not in Odoo'))
            done.add(a['id'])

    # 3. payee rules
    hist = None
    for l in lines:
        if l['id'] in done: continue
        ref = (l['payment_ref'] or '').lower()
        if re.search(r'invoice\s+\w+', ref):
            if hist is None:
                hist = call('account.bank.statement.line', 'search_read', [['is_reconciled', '=', True]], fields=['payment_ref', 'amount', 'date'])
            dup = [h for h in hist if ref_key(h['payment_ref']) == ref_key(ref) and abs(h['amount'] - l['amount']) < 0.005]
            if dup:
                held.append(dict(id=l['id'], date=l['date'], amount=l['amount'], cur=l['currency_id'][1], gbp=l['gbp'], ref=l['payment_ref'], why='possible double payment, same ref paid on ' + dup[0]['date']))
                continue
        rule = next((r for r in R['payee_rules'] if re.search(r['match'], ref)), None)
        if rule:
            set_counterpart(l, rule['id'])
            booked.append(dict(id=l['id'], date=l['date'], amount=l['amount'], cur=l['currency_id'][1], gbp=l['gbp'], ref=l['payment_ref'], to=rule['account']))
        else:
            held.append(dict(id=l['id'], date=l['date'], amount=l['amount'], cur=l['currency_id'][1], gbp=l['gbp'], ref=l['payment_ref'], why='new payee'))

    # unusual
    for x in booked + held:
        if abs(x['gbp']) >= LARGE_GBP:
            notes.append('large amount: %s %s %s (GBP %s) %s' % (x['date'], x['amount'], x['cur'], x['gbp'], x['ref']))
    seen = {}
    for x in booked:
        k = (x['date'], x['amount'], ref_key(x['ref']))
        seen[k] = seen.get(k, 0) + 1
    for k, n in seen.items():
        if n > 1 and 'fee for' not in k[2]:
            notes.append('%dx identical on %s: %s %s' % (n, k[0], k[1], k[2]))

    # checks
    still = call('account.bank.statement.line', 'search_read', [['is_reconciled', '=', False]], fields=['move_id'])
    mids = {s['move_id'][0] for s in still}
    sus = call('account.move.line', 'search_read', [['account_id', '=', SUSP], ['parent_state', '=', 'posted']], fields=['balance', 'move_id'])
    fit = call('account.move.line', 'search_read', [['account_id', '=', FIT], ['parent_state', '=', 'posted']], fields=['balance'])
    booked_ids = [x['id'] for x in booked]
    notrec = [b['id'] for b in call('account.bank.statement.line', 'read', booked_ids, fields=['is_reconciled']) if not b['is_reconciled']] if booked_ids and not DRY else []
    checks = dict(
        booked_not_reconciled=notrec,
        suspense_balance=round(sum(s['balance'] for s in sus), 2),
        suspense_on_open_lines=round(sum(s['balance'] for s in sus if s['move_id'][0] in mids), 2),
        transfer_account=round(sum(f['balance'] for f in fit), 2),
    )
    # all open lines incl. those held earlier
    allopen = call('account.bank.statement.line', 'search_read', [['is_reconciled', '=', False], ['date', '>', LOCK]],
                   fields=['id', 'date', 'journal_id', 'amount', 'currency_id', 'payment_ref', 'move_id'], order='date,id')
    for o in allopen:
        o['gbp'] = gbp_value(o)
    print(json.dumps(dict(lock_date=LOCK, dry=DRY, booked=booked, held_today=held, open_on_suspense=[
        dict(id=o['id'], date=o['date'], journal=o['journal_id'][1], amount=o['amount'], cur=o['currency_id'][1], gbp=o['gbp'], ref=o['payment_ref']) for o in allopen],
        notes=notes, checks=checks), indent=1, default=str))

if __name__ == '__main__':
    main()
