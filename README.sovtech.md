# pretix-bitpay, SovTech fork

Upstream: <https://github.com/pretix/pretix-bitpay> at tag `v1.5.3` (Apache-2.0). Branch
`sovtech-fixes` carries the fixes below; the pretix image for tickets.renaissance.rodeo installs it
**pinned by commit** (sovtech/alpha `kata/pretix/`). Version string `1.5.3+sovtech1`.
Scoped in SovereignTechnology/renaissance-rodeo#21 ("the BTCPay plugin needs fixes before we sell").

| # | upstream behaviour (`views.py process_invoice`) | fix |
|---|---|---|
| 1 | confirms the order on `paid`, which on-chain means **seen at 0 confirmations** | only `confirmed`/`complete` confirm. `paid` sets the payment pending and **holds the order 24 h** (`expires` pushed out, log `pretix_bitpay.order.held`) so the seat cannot expire under a buyer who already paid |
| 2 | `src["status"] == ("expired", "invalid")` compares a string with a tuple: never true, so expired and invalid (double-spent) invoices never fail the payment | `in` |
| 3 | its follow-on branch read `order.state in PAYMENT_STATE_CONFIRMED`; Order has no `state`, so fixing (2) would have raised `AttributeError` for a reversed confirmed payment | `payment.state == CONFIRMED` → payment failed + external refund recorded |
| 4 | a payment confirming after the seats are sold answers "Quota exceeded" and leaves the money held with no trace for an organizer | no ticket (the order stays expired; pretix itself records the payment as confirmed, which is what the manual refund needs), log + **notification type** `pretix_bitpay.payment.quota_exceeded` ("Crypto payment received, but no seats left (refund by hand)"): subscribe to it under Account → Notifications |
| 5 | a malformed webhook body raises (500) | 400. The body's status was, and is, never trusted: the invoice is re-read from BTCPay with the paired key |
| 6 | no call to BTCPay has a timeout (btcpay-python builds a bare `requests.Session`), and pairing catches only `ConnectionError`: a BTCPay that stops answering holds a sync gunicorn worker until gunicorn kills it (30 s), so two slow calls stall the whole shop | every call carries `BTCPAY_TIMEOUT` = (5, 15) s (bound on the client session; refund and pairing pass it too), and pairing catches every `RequestException`. A timeout at checkout is the existing "trouble communicating" message (2026-10-29) |

`transactionSpeed` stays `"medium"`, which BTCPay maps to **1 confirmation** for `confirmed`.
Set the rodeo store's own speed policy to match. Lightning invoices go straight to `confirmed`.

**Tests:** `tests/test_process_invoice.py`, one per fix 1–5; `tests/test_client_timeout.py` for 6. They run only as a GitLab CI job on a
SovTech Kata runner (never on a workstation or a bare host); `.gitlab-ci.yml` is ready, but **the
project has no runner assigned yet**. Upstream PR: offer fixes 1–5 once CI is green.
