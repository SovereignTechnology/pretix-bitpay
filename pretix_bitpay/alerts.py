"""
Money that arrived and did not simply become a ticket: one log entry on the order, one mail to the team.

Every reason uses the SAME action type, the one of the first case ("paid, but no seats left"). pretix
sends a notification only for a type that a user has switched on, and a new type starts switched off
for everybody: a new case under a type of its own would be silent again.
"""

from decimal import Decimal, InvalidOperation
from django.utils.translation import gettext_lazy as _

ALERT = "pretix_bitpay.payment.quota_exceeded"

NO_SEAT = "no_seat"
TWICE = "twice"
SHORT = "short"
OVER = "over"
LATE = "late"
PART = "part"
UNCONFIRMED = "unconfirmed"

# What happened, and what to do about it. Shown in the order's history and in the mail.
REASONS = {
    NO_SEAT: _(
        "The payment is confirmed, but the order had run out or its places were gone, so there is no ticket. "
        "If there is a place: extend the payment term, then mark the order as paid. "
        "If not: send the money back and record a manual refund."
    ),
    TWICE: _(
        "The payment is confirmed, but the order did not need it: it was already paid another way, or it was "
        "canceled. Send the money back and record a manual refund."
    ),
    SHORT: _(
        "The payment is confirmed, but the order costs more than that, so there is no ticket yet. "
        "Ask the buyer for the rest, or send the money back and record a manual refund."
    ),
    OVER: _(
        "The order is paid and its tickets are out, but more money arrived than the order costs. "
        "The difference belongs to the buyer."
    ),
    LATE: _(
        "The whole amount arrived after the time for the payment had ended, so there is no ticket yet. "
        "Is the order still unpaid and is there a place? Extend its payment term if it has expired, then mark the "
        "invoice as settled in BTCPay: the ticket goes out by itself. If not, send the money back in BTCPay."
    ),
    PART: _(
        "Only a part of the amount arrived before the time for the payment ended, so there is no ticket. "
        "Send the money back in BTCPay, or agree with the buyer."
    ),
    UNCONFIRMED: _(
        "The payment was seen, but it was not confirmed in time and the invoice was given up, so there is no "
        "ticket. Look in BTCPay whether the money arrived after all."
    ),
}


def reason_text(data):
    return REASONS.get((data or {}).get("reason"), REASONS[NO_SEAT])


def _number(value):
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _methods(src):
    methods = src.get("cryptoInfo")
    return (
        [m for m in methods if isinstance(m, dict)] if isinstance(methods, list) else []
    )


def _sums(src):
    """
    What has arrived for an invoice, per currency. BTCPay lists a payment once under every method of
    its currency (on-chain, Lightning, LNURL), so each id counts once.
    """
    seen = {}
    for method in _methods(src):
        for p in method.get("payments") or []:
            value = _number(p.get("value"))
            if value:
                seen[p.get("id")] = (method.get("cryptoCode") or "", value)
    sums = {}
    for code, value in seen.values():
        sums[code] = sums.get(code, 0) + value
    return sums


def received(src):
    """The same in words, e.g. "0.00027664 BTC", or "" for nothing."""
    sums = _sums(src)
    return ", ".join(f"{sums[code]:f} {code}".strip() for code in sorted(sums))


def paid_in_full(src):
    """Whether what has arrived covers the invoice: some method has nothing due any more."""
    return bool(received(src)) and any(
        _number(m.get("due")) is not None and _number(m.get("due")) <= 0
        for m in _methods(src)
    )


def paid_too_much(src):
    """
    "paidOver" is only written down until an invoice is settled. Who sends twice to the same invoice
    after that shows in the amounts alone.
    """
    if src.get("exceptionStatus") == "paidOver":
        return True
    due = {}
    for m in _methods(src):
        total = _number(m.get("totalDue"))
        if total:
            code = m.get("cryptoCode") or ""
            due[code] = max(due.get(code, 0), total)
    return any(code in due and value > due[code] for code, value in _sums(src).items())


def alert(order, payment, src, reason, **more):
    """
    Tell the team, once per invoice, reason and amount. BTCPay reports every change at least twice,
    and again after each answer it did not like. The caller holds the lock on the order.
    """
    data = {
        "reason": reason,
        "invoice": src.get("id"),
        "received": received(src),
        "local_id": payment.local_id,
        "amount": str(payment.amount),
        **more,
    }
    for entry in order.all_logentries().filter(action_type=ALERT):
        old = entry.parsed_data
        if any(old.get(k) != data[k] for k in ("invoice", "received")):
            continue
        # "Send it back" has been said of the whole amount: say nothing of a difference on top.
        if old.get("reason") == reason or (
            reason == OVER and old.get("reason") in (NO_SEAT, TWICE, SHORT)
        ):
            return
    order.log_action(ALERT, data=data)
