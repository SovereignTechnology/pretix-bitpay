"""
No bitcoin arrives without a ticket or a word to the team (SovTech fixes 7 to 10, 2026-12-23).

Until then the plugin dropped money without a trace when
 a. the buyer had paid and pressed "Re-try payment", or the team marked the order as paid in cash:
    pretix cancels the payment, and a canceled payment was ignored when its money arrived;
 b. the invoice was paid late or in part: the payment failed, and nobody was told
    (it happened in November 2026);
 c. pretix's locks timed out: confirm() had already saved the payment, and the next try did nothing.

The invoices below have the shape BTCPay 2.5.1 sends (InvoiceEntity.EntityToDTO), checked against
those the shop stored in 2026: every payment is listed once under each of the three methods.
"""
import hashlib
import json
from datetime import timedelta
from decimal import Decimal

import pytest
from django.conf import settings
from django.test import RequestFactory
from django.utils.timezone import now
from pretix.base.models import (
    NotificationSetting, Order, OrderPayment, OrderRefund, OutgoingMail, Team, User,
)
from pretix.base.payment import PaymentException
from pretix.base.services import locking
from pretix.base.services.orders import extend_order

from pretix_bitpay import alerts, views
from pretix_bitpay.models import ReferencedBitPayObject
from pretix_bitpay.payment import BitPay

from .test_process_invoice import env, fake, make_order  # NOQA: F401

PRICE = Decimal("0.00100000")


def btcpay(status, exception=False, paid=(), inv="INV1"):
    """`paid`: amounts in BTC, one payment each."""
    payments = [
        {"id": f"tx{i}", "value": float(v), "fee": 0.0, "confirmed": False, "completed": False}
        for i, v in enumerate(paid)
    ]
    total = sum(Decimal(v) for v in paid)
    return {
        "id": inv, "status": status, "exceptionStatus": exception, "price": 100.0, "currency": "USD",
        "cryptoInfo": [
            {
                "cryptoCode": "BTC", "paymentType": method, "payments": payments,
                "paid": str(total), "due": str(max(PRICE - total, Decimal(0))), "totalDue": str(PRICE),
            }
            for method in ("BTC-CHAIN", "BTC-LN", "BTC-LNURL")
        ],
    }


@pytest.fixture
def hear(fake):  # NOQA: F811
    """BTCPay changes the invoice and reports it, always twice, as it does."""
    def f(order, payment, *args, times=2, **kwargs):
        src = btcpay(*args, inv=payment.order.code, **kwargs)
        fake.invoices[src["id"]] = src
        for _ in range(times):
            r = views.process_invoice(order, payment, src["id"])
        order.refresh_from_db()
        payment.refresh_from_db()
        return r
    return f


def new_order(env, code, **kwargs):  # NOQA: F811
    return make_order(env, code, ref=code, **kwargs)


def told(order):
    return [
        (e.parsed_data["reason"], e.parsed_data["received"])
        for e in order.all_logentries().filter(action_type=alerts.ALERT).order_by("pk")
    ]


def cash(order):
    p = order.payments.create(provider="manual", state=OrderPayment.PAYMENT_STATE_CREATED, amount=order.total)
    p.confirm()
    order.refresh_from_db()
    assert order.status == Order.STATUS_PAID


# --- nothing to report ------------------------------------------------------------------------------

def test_a_normal_payment_says_nothing(env, hear):  # NOQA: F811
    order, payment = new_order(env, "GOOD1")
    hear(order, payment, "new")
    hear(order, payment, "paid", paid=["0.001"])
    hear(order, payment, "complete", paid=["0.001"])
    assert order.status == Order.STATUS_PAID
    assert told(order) == []


def test_an_invoice_that_nobody_paid_says_nothing(env, hear):  # NOQA: F811
    order, payment = new_order(env, "NOPAY")
    hear(order, payment, "expired")
    assert payment.state == OrderPayment.PAYMENT_STATE_FAILED
    assert told(order) == []


# --- a. pretix had given the payment up --------------------------------------------------------------

@pytest.mark.parametrize("given_up", ["canceled", "failed"])
def test_money_for_a_payment_that_pretix_gave_up_makes_the_ticket(env, hear, given_up):  # NOQA: F811
    order, payment = new_order(env, "RETRY")
    payment.state = given_up
    payment.save()
    hear(order, payment, "complete", paid=["0.001"])
    assert payment.state == OrderPayment.PAYMENT_STATE_CONFIRMED
    assert order.status == Order.STATUS_PAID
    assert told(order) == []


def test_retry_then_both_invoices_are_paid(env, hear):  # NOQA: F811
    order, first = new_order(env, "BOTH1")
    BitPay(order.event).cancel_payment(first)      # what "Re-try payment" does
    second = order.payments.create(provider="bitpay", state=OrderPayment.PAYMENT_STATE_CREATED, amount=order.total)

    hear(order, first, "paid", paid=["0.001"])     # 0 confirmations: held, no ticket
    assert first.state == OrderPayment.PAYMENT_STATE_PENDING
    assert order.status == Order.STATUS_PENDING
    assert order.expires > now() + timedelta(hours=23)

    hear(order, first, "complete", paid=["0.001"])
    assert order.status == Order.STATUS_PAID
    assert told(order) == []

    hear(order, second, "complete", paid=["0.001"])
    assert second.state == OrderPayment.PAYMENT_STATE_CONFIRMED     # so that it can be refunded
    assert order.pending_sum == Decimal("-100.00")
    assert told(order) == [("twice", "0.001 BTC")]


def test_bitcoin_after_the_order_was_paid_in_cash(env, hear):  # NOQA: F811
    order, payment = new_order(env, "CASH1")
    BitPay(order.event).cancel_payment(payment)
    cash(order)
    hear(order, payment, "complete", paid=["0.001"])
    assert payment.state == OrderPayment.PAYMENT_STATE_CONFIRMED
    assert order.status == Order.STATUS_PAID
    assert told(order) == [("twice", "0.001 BTC")]


def test_bitcoin_for_a_canceled_order(env, hear):  # NOQA: F811
    order, payment = new_order(env, "GONE1", status=Order.STATUS_CANCELED)
    hear(order, payment, "complete", paid=["0.001"])
    assert payment.state == OrderPayment.PAYMENT_STATE_CONFIRMED
    assert order.status == Order.STATUS_CANCELED
    assert told(order) == [("twice", "0.001 BTC")]


def test_the_order_became_dearer_meanwhile(env, hear):  # NOQA: F811
    order, payment = new_order(env, "DEAR1")
    Order.objects.filter(pk=order.pk).update(total=Decimal("150.00"))
    hear(order, payment, "complete", paid=["0.001"])
    assert order.status == Order.STATUS_PENDING
    assert told(order) == [("short", "0.001 BTC")]


def test_more_than_the_price(env, hear):  # NOQA: F811
    order, payment = new_order(env, "OVER1")
    hear(order, payment, "complete", "paidOver", paid=["0.0015"])
    assert order.status == Order.STATUS_PAID
    assert told(order) == [("over", "0.0015 BTC")]


def test_sent_twice_to_the_same_invoice(env, hear):  # NOQA: F811
    # BTCPay does not write "paidOver" down for an invoice that is settled already.
    order, payment = new_order(env, "OVER2")
    hear(order, payment, "complete", paid=["0.001"])
    assert told(order) == []
    hear(order, payment, "complete", paid=["0.001", "0.001"])
    assert payment.state == OrderPayment.PAYMENT_STATE_CONFIRMED
    assert told(order) == [("over", "0.002 BTC")]


def test_too_much_for_an_order_that_needed_nothing_is_told_once(env, hear):  # NOQA: F811
    order, payment = new_order(env, "OVER3")
    cash(order)
    hear(order, payment, "complete", "paidOver", paid=["0.0015"])
    assert told(order) == [("twice", "0.0015 BTC")]


def test_an_old_answer_does_not_take_a_ticket_back(env, fake, hear):  # NOQA: F811
    # "expired, paid late" was fetched, then waited for the lock while the team settled the invoice.
    order, payment = new_order(env, "STALE")
    hear(order, payment, "complete", "marked", paid=["0.001"])
    answers = [btcpay("expired", "paidLater", paid=["0.001"], inv="STALE"), dict(fake.invoices["STALE"])]
    fake.get_invoice = lambda invoice_id: answers.pop(0)
    views.process_invoice(order, payment, "STALE")
    payment.refresh_from_db()
    assert answers == []
    assert payment.state == OrderPayment.PAYMENT_STATE_CONFIRMED
    assert not order.refunds.exists()


def test_a_refunded_payment_stays_refunded(env, hear):  # NOQA: F811
    order, payment = new_order(env, "BACK1")
    hear(order, payment, "complete", paid=["0.001"])
    payment.state = OrderPayment.PAYMENT_STATE_REFUNDED
    payment.save()
    hear(order, payment, "complete", paid=["0.001"])
    assert payment.state == OrderPayment.PAYMENT_STATE_REFUNDED
    assert told(order) == []


# --- b. late, in part, never confirmed ----------------------------------------------------------------

@pytest.mark.parametrize("exception", ["paidLate", "paidLater", False])
def test_all_of_it_but_late(env, hear, exception):  # NOQA: F811
    # False: the first report comes a moment before BTCPay has written down that it was late.
    order, payment = new_order(env, "LATE1")
    hear(order, payment, "expired")
    assert payment.state == OrderPayment.PAYMENT_STATE_FAILED
    hear(order, payment, "expired", exception, paid=["0.001"])
    hear(order, payment, "expired", "paidLater", paid=["0.001"])
    assert order.status == Order.STATUS_PENDING                     # no ticket yet
    assert payment.state == OrderPayment.PAYMENT_STATE_PENDING      # and no "pay again" either
    assert order.expires > now() + timedelta(hours=23)              # the place waits for the team
    assert order.all_logentries().filter(action_type="pretix_bitpay.order.held").count() == 1
    assert told(order) == [("late", "0.001 BTC")]

    hear(order, payment, "complete", "marked", paid=["0.001"])      # "Mark as settled" in BTCPay
    assert payment.state == OrderPayment.PAYMENT_STATE_CONFIRMED
    assert order.status == Order.STATUS_PAID
    assert len(told(order)) == 1


def test_late_and_given_back(env, hear):  # NOQA: F811
    order, payment = new_order(env, "LATE2")
    hear(order, payment, "expired", "paidLater", paid=["0.001"])
    hear(order, payment, "invalid", "marked", paid=["0.001"])       # "Mark as invalid" in BTCPay
    assert payment.state == OrderPayment.PAYMENT_STATE_FAILED
    assert order.status == Order.STATUS_PENDING
    assert len(told(order)) == 1


def test_late_for_an_order_that_has_expired(env, hear):  # NOQA: F811
    env[0].settings.payment_term_accept_late = False                # as in the shop
    order, payment = new_order(env, "LATE3", status=Order.STATUS_EXPIRED, expires_in=-timedelta(hours=1))
    hear(order, payment, "expired", "paidLater", paid=["0.001"])
    assert order.status == Order.STATUS_EXPIRED
    assert order.expires < now()                                    # its place is not taken back
    assert told(order) == [("late", "0.001 BTC")]

    # what the message tells the team to do
    extend_order(order, now() + timedelta(days=1))
    hear(order, payment, "complete", "marked", paid=["0.001"])
    assert order.status == Order.STATUS_PAID


def test_late_and_settled_before_the_order_was_extended(env, hear):  # NOQA: F811
    env[0].settings.payment_term_accept_late = False
    order, payment = new_order(env, "LATE4", status=Order.STATUS_EXPIRED, expires_in=-timedelta(hours=1))
    hear(order, payment, "expired", "paidLater", paid=["0.001"])
    hear(order, payment, "complete", "marked", paid=["0.001"])
    assert order.status == Order.STATUS_EXPIRED
    assert payment.state == OrderPayment.PAYMENT_STATE_CONFIRMED
    assert [r for r, _ in told(order)] == ["late", "no_seat"]


def test_late_after_a_second_invoice_paid_the_order(env, hear):  # NOQA: F811
    order, first = new_order(env, "LATE5")
    hear(order, first, "expired")
    second = order.payments.create(provider="bitpay", state=OrderPayment.PAYMENT_STATE_CREATED, amount=order.total)
    hear(order, second, "complete", paid=["0.001"])
    assert order.status == Order.STATUS_PAID
    hear(order, first, "expired", "paidLater", paid=["0.001"])
    assert first.state == OrderPayment.PAYMENT_STATE_FAILED
    assert order.status == Order.STATUS_PAID
    assert told(order) == [("late", "0.001 BTC")]


def test_only_a_part(env, hear):  # NOQA: F811
    order, payment = new_order(env, "PART1")
    ends = order.expires
    hear(order, payment, "new", "paidPartial", paid=["0.0002"])     # there is still time
    assert told(order) == []
    hear(order, payment, "expired", "paidPartial", paid=["0.0002"])
    assert payment.state == OrderPayment.PAYMENT_STATE_FAILED
    assert order.expires == ends                                    # a crumb does not keep a place
    assert told(order) == [("part", "0.0002 BTC")]


def test_a_part_that_came_after_the_end(env, hear):  # NOQA: F811
    # BTCPay reports it once, possibly before it has written "paidPartial" down.
    order, payment = new_order(env, "PART2")
    hear(order, payment, "expired")
    hear(order, payment, "expired", paid=["0.0002"])
    hear(order, payment, "expired", "paidPartial", paid=["0.0002"])
    hear(order, payment, "expired", "paidPartial", paid=["0.0002", "0.0003"])
    assert told(order) == [("part", "0.0002 BTC"), ("part", "0.0005 BTC")]


def test_seen_but_never_confirmed(env, hear):  # NOQA: F811
    order, payment = new_order(env, "SLOW1")
    hear(order, payment, "paid", paid=["0.001"])
    hear(order, payment, "invalid", paid=["0.001"])
    assert payment.state == OrderPayment.PAYMENT_STATE_FAILED
    assert order.status == Order.STATUS_PENDING
    assert told(order) == [("unconfirmed", "0.001 BTC")]


def test_reversed_after_confirmation_is_still_an_external_refund(env, hear):  # NOQA: F811
    order, payment = new_order(env, "REV02")
    hear(order, payment, "complete", paid=["0.001"])
    hear(order, payment, "invalid", "marked", paid=["0.001"])
    assert payment.state == OrderPayment.PAYMENT_STATE_FAILED
    assert order.refunds.filter(source=OrderRefund.REFUND_SOURCE_EXTERNAL).count() == 1


# --- c. pretix's locks timed out -----------------------------------------------------------------------

def test_a_lock_timeout_leaves_nothing_half_done(env, hear, monkeypatch):  # NOQA: F811
    # An expired order takes its place back, which needs pretix's locks.
    order, payment = new_order(env, "LOCK1", status=Order.STATUS_EXPIRED, expires_in=-timedelta(hours=1))
    with monkeypatch.context() as m:
        def busy(*args, **kwargs):
            raise locking.LockTimeoutException()
        m.setattr(locking, "lock_objects", busy)
        r = hear(order, payment, "complete", paid=["0.001"], times=1)
    assert r.status_code == 503                                     # BTCPay tries again in ten minutes
    assert payment.state == OrderPayment.PAYMENT_STATE_CREATED
    assert not order.all_logentries().filter(action_type="pretix.event.order.payment.confirmed").exists()

    r = hear(order, payment, "complete", paid=["0.001"])
    assert r.status_code == 200
    assert payment.state == OrderPayment.PAYMENT_STATE_CONFIRMED
    assert order.status == Order.STATUS_PAID
    assert told(order) == []


# --- the buyer's page and the team's button --------------------------------------------------------------

@pytest.fixture
def shop(env):  # NOQA: F811
    event = env[0]
    event.settings.payment_bitpay__enabled = True
    event.settings.payment_bitpay_token = "merchant-token"
    event.settings.payment_bitpay_url = "https://btcpay.invalid"
    return event


def page(client, order, tail=""):
    r = client.get(f"/rodeo/rodeo/order/{order.code}/{order.secret}/{tail}", follow=True)
    assert r.status_code == 200
    return r.content.decode()


def test_a_buyer_who_has_paid_is_not_asked_to_pay_again(env, shop, hear, client):  # NOQA: F811
    order, payment = new_order(env, "PAGE1")
    assert "/pay/change" in page(client, order)                     # nothing sent yet: may try again
    hear(order, payment, "paid", paid=["0.001"])
    html = page(client, order)
    assert "/pay/change" not in html
    assert "waiting for an answer from the payment provider" in html
    assert "currently pending" in page(client, order, "pay/change")  # nor by an old link


def test_no_second_invoice_while_the_first_one_confirms(env, shop, hear):  # NOQA: F811
    order, first = new_order(env, "PAGE2")
    BitPay(order.event).cancel_payment(first)
    second = order.payments.create(provider="bitpay", state=OrderPayment.PAYMENT_STATE_CREATED, amount=order.total)
    hear(order, first, "paid", paid=["0.001"])
    request = RequestFactory().get("/")
    request.session = {}
    with pytest.raises(PaymentException, match="currently pending"):    # FakeClient cannot make one
        BitPay(order.event).execute_payment(request, second)
    assert not ReferencedBitPayObject.objects.filter(payment=second).exists()


@pytest.mark.parametrize("busy", [False, True])
def test_the_buyer_comes_back_from_btcpay(env, shop, fake, client, monkeypatch, busy):  # NOQA: F811
    # The page asks BTCPay itself, for a buyer who is faster than the webhook.
    order, payment = new_order(env, "BACK2", status=Order.STATUS_EXPIRED, expires_in=-timedelta(hours=1))
    payment.info = json.dumps({"id": "BACK2"})
    payment.save()
    fake.invoices["BACK2"] = btcpay("complete", paid=["0.001"], inv="BACK2")
    session = client.session
    session["payment_bitpay_order_secret"] = order.secret
    session.save()
    client.cookies["pretix_session"] = client.cookies[settings.SESSION_COOKIE_NAME] = session.session_key
    if busy:
        def lock_objects(*args, **kwargs):
            raise locking.LockTimeoutException()
        monkeypatch.setattr(locking, "lock_objects", lock_objects)
    digest = hashlib.sha1(order.secret.lower().encode()).hexdigest()
    r = client.get(f"/rodeo/rodeo/bitpay/return/{order.code}/{digest}/{payment.pk}/")
    order.refresh_from_db()
    payment.refresh_from_db()
    assert r.status_code == 302
    if busy:                                                        # nothing half done; the webhook will do it
        assert (order.status, payment.state) == (Order.STATUS_EXPIRED, OrderPayment.PAYMENT_STATE_CREATED)
    else:
        assert (order.status, payment.state) == (Order.STATUS_PAID, OrderPayment.PAYMENT_STATE_CONFIRMED)
        assert r["Location"].endswith("?paid=yes")


@pytest.fixture
def team(env, client):  # NOQA: F811
    user = User.objects.create_user("team@example.org", "a-long-enough-dummy")
    t = Team.objects.create(organizer=env[0].organizer, name="Team", all_events=True, all_event_permissions=True)
    t.members.add(user)
    client.force_login(user)
    return user


@pytest.mark.parametrize("seen", [False, True])
def test_the_team_takes_cash_while_bitcoin_is_on_its_way(env, shop, hear, client, team, seen):  # NOQA: F811
    order, payment = new_order(env, "DESK1")
    if seen:
        hear(order, payment, "paid", paid=["0.001"])
    r = client.post(
        f"/control/event/rodeo/rodeo/orders/{order.code}/transition",
        {"status": "p", "amount": "100.00", "payment_date": now().strftime("%Y-%m-%d"), "send_email": ""},
        follow=True,
    )
    assert r.status_code == 200
    order.refresh_from_db()
    assert order.status == Order.STATUS_PAID
    assert order.payments.get(provider="manual").state == OrderPayment.PAYMENT_STATE_CONFIRMED
    hear(order, payment, "complete", paid=["0.001"])
    assert payment.state == OrderPayment.PAYMENT_STATE_CONFIRMED
    assert told(order) == [("twice", "0.001 BTC")]


# --- the message ------------------------------------------------------------------------------------------

def test_the_mail_that_is_already_switched_on(env, hear, team, django_capture_on_commit_callbacks):  # NOQA: F811
    # One setting, made in 2026 for "paid, but no seats left": it must carry every new case as well.
    NotificationSetting.objects.create(
        user=team, event=None, method="mail", enabled=True, action_type="pretix_bitpay.payment.quota_exceeded",
    )
    order, payment = new_order(env, "MAIL1")
    with django_capture_on_commit_callbacks(execute=True):
        hear(order, payment, "expired", "paidLater", paid=["0.001"])
    mails = [m for m in OutgoingMail.objects.all() if m.to == ["team@example.org"]]
    assert len(mails) == 1
    assert "MAIL1" in mails[0].subject and "needs a look" in mails[0].subject
    for body in (mails[0].body_plain, mails[0].body_html):
        assert "mark the invoice as settled in BTCPay" in body
        assert "0.001 BTC" in body
        assert "/orders/MAIL1/" in body


@pytest.mark.parametrize("reason", list(alerts.REASONS) + [None])
def test_every_reason_has_its_words_in_the_history(env, reason):  # NOQA: F811
    order, payment = new_order(env, "WORDS")
    order.log_action(alerts.ALERT, data={"reason": reason} if reason else {})    # None: an entry from before
    shown = str(order.all_logentries().get(action_type=alerts.ALERT).display())
    assert shown == str(alerts.REASONS[reason or alerts.NO_SEAT])


def test_amounts():
    assert alerts.received({}) == ""
    assert alerts.received({"cryptoInfo": "█"}) == ""                # pretix's data shredder
    assert alerts.received({"cryptoInfo": [None, {"payments": None}]}) == ""
    assert alerts.received({"cryptoInfo": [{"payments": [{"id": "x", "value": "NaN"}]}]}) == ""
    assert alerts.received(json.loads(json.dumps(btcpay("expired", paid=["0.00000001"])))) == "0.00000001 BTC"
    assert alerts.received(btcpay("expired", paid=["0.1", "0.2"])) == "0.3 BTC"
    assert not alerts.paid_in_full(btcpay("expired"))
    assert not alerts.paid_in_full(btcpay("expired", paid=["0.0009"]))
    assert alerts.paid_in_full(btcpay("expired", paid=["0.0009", "0.0001"]))
    assert not alerts.paid_too_much(btcpay("complete", paid=["0.001"]))
    assert not alerts.paid_too_much({"status": "complete", "price": 100.0})
    assert alerts.paid_too_much(btcpay("complete", paid=["0.00100001"]))
