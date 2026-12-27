# pretix-bitpay, SovTech fork

Upstream: <https://github.com/pretix/pretix-bitpay> at tag `v1.5.3` (Apache-2.0). Branch
`sovtech-fixes` carries the fixes below; the pretix image for tickets.renaissance.rodeo installs it
**pinned by commit** (sovtech/alpha `kata/pretix/`). Version string `1.5.3+sovtech2`
(`+sovtech1` = fixes 1 to 6).
Scoped in SovereignTechnology/renaissance-rodeo#21 ("the BTCPay plugin needs fixes before we sell").

| # | upstream behaviour (`views.py process_invoice`) | fix |
|---|---|---|
| 1 | confirms the order on `paid`, which on-chain means **seen at 0 confirmations** | only `confirmed`/`complete` confirm. `paid` sets the payment pending and **holds the order 24 h** (`expires` pushed out, log `pretix_bitpay.order.held`) so the seat cannot expire under a buyer who already paid |
| 2 | `src["status"] == ("expired", "invalid")` compares a string with a tuple: never true, so expired and invalid (double-spent) invoices never fail the payment | `in` |
| 3 | its follow-on branch read `order.state in PAYMENT_STATE_CONFIRMED`; Order has no `state`, so fixing (2) would have raised `AttributeError` for a reversed confirmed payment | `payment.state == CONFIRMED` → payment failed + external refund recorded |
| 4 | a payment confirming after the seats are sold answers "Quota exceeded" and leaves the money held with no trace for an organizer | no ticket (the order stays expired; pretix itself records the payment as confirmed, which is what the manual refund needs), log + **notification type** `pretix_bitpay.payment.quota_exceeded` ("Crypto payment received, but no seats left (refund by hand)"): subscribe to it under Account → Notifications |
| 5 | a malformed webhook body raises (500) | 400. The body's status was, and is, never trusted: the invoice is re-read from BTCPay with the paired key |
| 6 | no call to BTCPay has a timeout (btcpay-python builds a bare `requests.Session`), and pairing catches only `ConnectionError`: a BTCPay that stops answering holds a sync gunicorn worker until gunicorn kills it (30 s), so two slow calls stall the whole shop | every call carries `BTCPAY_TIMEOUT` = (5, 15) s (bound on the client session; refund and pairing pass it too), and pairing catches every `RequestException`. A timeout at checkout is the existing "trouble communicating" message (2026-10-29) |
| 7 | money for a payment that pretix has given up (canceled by "Re-try payment" or by "Mark as paid", or failed) is ignored: no ticket, no word | it counts like any other: the ticket goes out, or, if the order did not need it, the team is told (`twice`). While a payment is pending (seen), the buyer is offered no "Re-try payment" and gets no second invoice |
| 8 | an invoice paid late, in part, or never confirmed only fails the payment (it happened in November 2026). BTCPay calls late `paidLater`, not `paidLate` as BitPay does, and never says whether such a payment confirmed | the team is told (`late`, `part`, `unconfirmed`). The whole amount but late: no ticket by itself, the payment is pending and the place is held 24 h; **"Mark as settled" in BTCPay then sends the ticket** (extend the order first if it has expired) |
| 9 | when pretix's locks time out (only for an order that has expired, in an event that accepts late payments: not the 2027 edition), the 503 is answered inside the transaction: the payment stays confirmed, the order unpaid, and BTCPay's next try does nothing | everything rolls back, and the next try makes the ticket |
| 10 | more than the price (`paidOver`, or a second payment to a settled invoice, which only shows in the amounts) goes unnoticed | the ticket goes out and the team is told (`over`) |

Fixes 7 to 10 tell the team with the notification type of fix 4, once per invoice, reason and amount: pretix has a new
type switched off for everybody. `pretix_bitpay/alerts.py` has each reason with what to do about it (shown in the
order's history and in the mail).

**Not covered:** a webhook that never arrives (BTCPay tries for an hour; nothing asks it later), and money that comes
after BTCPay has stopped watching the invoice (the store's monitoring time).

`transactionSpeed` stays `"medium"`, which BTCPay maps to **1 confirmation** for `confirmed`.
Set the rodeo store's own speed policy to match. Lightning invoices go straight to `confirmed`.

**Tests:** `tests/test_process_invoice.py`, one per fix 1–5; `tests/test_client_timeout.py` for 6;
`tests/test_money_without_ticket.py` for 7–10. They run as a GitLab CI job on a SovTech Kata runner (never on a workstation or
a bare host). `tests/e2e/run.sh` is by hand, in a throwaway guest, before a change of plugin, pretix or BTCPay goes live:
real bitcoind (regtest), NBXplorer and BTCPay, and two shops on PostgreSQL, one with this plugin and one with the last one.
On-chain only: Lightning is not in it.
