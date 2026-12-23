# OZAP LIMITED: booking rules (Odoo)

> The machine-readable rules used by the daily run are in `bookkeeping/ozap_rules.json`. That file is leading. Add new payees there.

Read this first before booking anything for OZAP.

## Connection

- Odoo: https://sfuk-051-ozap-limited.odoo.com
- Database: sfuk-051-ozap-limited
- User: Elsayed (user id 20). The API key is not stored here. Ask Elsayed for it.
- Company: OZAP LIMITED, UK, GBP. Not VAT registered. Book everything without VAT.
- Financial year 1: 11-02-2025 to 28-02-2026 (two CT periods: 11-02-2025 to 10-02-2026 and 11-02-2026 to 28-02-2026).

## Standing instruction

- Book new bank lines automatically when the supplier or pattern is already in this file.
- A supplier or pattern not in this file: leave it on suspense (120002) and ask Elsayed.

## Banks

| Journal | Account | Currency |
|---|---|---|
| Revolut GBP | 120005 | GBP |
| Revolut USD | 120006 | USD |
| Revolut EUR | 120007 | EUR |
| PayPal (Zsofia) | 120100 | GBP (PayPal account in Zsofia's name, OZAP money) |

Exchange rates: daily rates from the Revolut statements (EUR, USD, HUF), ECB for EUR before 17-03-2025.

## Revenue

| Pattern | Account |
|---|---|
| Payment from Stripe Payments UK Ltd | 400000 Sales |
| Stripe fees | 791100 Stripe fees, per month from the Stripe balance summary, credit 400000 (gross-up) |
| Stripe balance at a period end | Dr 123300 Stripe Clearing / Cr 400000, reverse the next day |
| PayPal sales | 400000, fees 791000, balance on 120100 |

## Suppliers

| Supplier / bank text | Account | Partner |
|---|---|---|
| NSDL LIMITED DL8887 | 500000 Cost of sales | NSDL Limited |
| MUXUE TRADE LIMITED | 500000 Cost of sales | MUXUE TRADE LIMITED |
| CJ Dropshipping | 500000 Cost of sales | CJ Dropshipping |
| ROAS Trading B.V. (payments and refunds) | 600000 Advertising | ROAS Trading B.V. |
| Pinterest Ads | 600000 Advertising | Pinterest |
| Klaviyo, Lossus Marketing | 600000 Advertising | |
| Shopify, Veed, Paddle (Timedoctor), Mpp, Reamaze, Higgsfield, OpenAI/ChatGPT, KrispCall, Namecheap, Canva, GoDaddy, xAI/Grok, CapCut, Gethookd, Octo Browser, Sm.nord, Funnelish | 751100 Subscriptions | own partner |
| Didi (Lp*didi, refunds included) | 751000 Software | Didi |
| Revolut Business plan fee / Company Ultimate plan fee | 791000 Bank fees | Revolut Business |
| Every line starting with "Fee for" | 791000 Bank fees | |
| Suits Finance UK, 1st Formations | 751300 Administration fees | |
| BASIQ LTD (paid to Estenatura) | 751400 Formation costs | |
| Gotogate (flights) | 850000 Other travel costs | |
| Market Big LLC (coaching) | 810000 Training and documentation | agreement attached, no invoices |
| Wfp.it, Klook | 771000 Sundry expenses | |

## Freelancers (702100 Freelancers)

| Paid to | Real freelancer (partner on the bill) |
|---|---|
| Durr E Adan | Durr E Adan |
| Arriane Paradero | Arriane Paradero |
| Marjhurie Q. Tizon | Marjhurie Q. Tizon |
| Marjohn Lasagas, Nina Eimerine O. Rubilla | Nina Eimerine O. Rubilla |
| Junaid Ahmed | Shahwar (video editor) |
| Ronakben Patel | Ronakben Patel |
| Mahnoor Bashir | Mahnoor Bashir |
| Onlinejobsph | Onlinejobsph |

## Zsofia Baksa (director, = Zsofia Pintér, VAT NL004519812B73, KvK 87991349)

| What | Account |
|---|---|
| Her monthly invoices (INV-YYYY-NNN) | 702200 Director's service fees |
| Costs she paid privately for OZAP (ROAS, CJ, Veed, Feb–Jul 2025) | cost account, credit 210300 Amounts owed to director. Fully repaid, balance 0. |
| Loan from OZAP to her (€11,000, repay by 16-06-2027, agreement attached) | 110500 Director's loan account – Zsofia Baksa |
| Her repayments of the loan | against 110500 |
| Private items | 799100 Private / non-deductible expenses |

## How invoices are booked

- Supplier invoice in its own currency, attach the PDF, match to the bank payment.
- The difference between invoice and payment goes on 770000 Exchange gains/losses, as a line in the payment entry itself.
- No invoice yet: book the bank line directly on the cost account, add the invoice later.

## Still open

- Whop*facelesslaunch (16-12-2026, £3,908.51): unknown, on suspense.
- Best Western (24-11-2026) and Trip.com (25-11-2026): Hong Kong trip, proposed 850000, waiting for confirmation.
