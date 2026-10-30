"""
The SovTech fixes to process_invoice (sovtech-fixes branch), each pinned by a test:

1. `paid` (seen, 0 confirmations on-chain) never issues a ticket; it holds the order instead.
2. `confirmed` / `complete` are the only statuses that confirm the payment.
3. `expired` / `invalid` fail the payment (upstream compared a string with a tuple: never true).
4. `invalid` after confirmation is recorded as an external refund (upstream read `order.state`,
   which does not exist, so this branch raised once (3) was fixed).
5. A payment confirming after the seats are gone keeps no ticket (the order stays expired; pretix
   itself records the payment as confirmed, which is what a manual refund needs), and logs the
   notification action an organizer can subscribe to.
6. The webhook body's status is never trusted; malformed bodies are a 400, not a 500.
7. That notification action is a registered notification type for the event, and builds a
   notification naming the order (pretix 2026.9 reworked notification types, #6462).
"""
import json
from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils.timezone import now
from pretix.base.models import (
    Event, Item, Order, OrderPayment, OrderPosition, OrderRefund, Organizer, Quota,
)
from pretix.base.notifications import get_all_notification_types

from pretix_bitpay import views
from pretix_bitpay.models import ReferencedBitPayObject
from pretix_bitpay.payment import BitPay


class FakeClient:
    def __init__(self):
        self.invoices = {}

    def get_invoice(self, invoice_id):
        return dict(self.invoices[invoice_id])


@pytest.fixture
def fake(monkeypatch):
    c = FakeClient()
    monkeypatch.setattr(BitPay, "client", property(lambda self: c))
    return c


@pytest.fixture
def env(db):
    o = Organizer.objects.create(name="Rodeo", slug="rodeo")
    event = Event.objects.create(
        organizer=o, name="Rodeo", slug="rodeo", plugins="pretix_bitpay",
        date_from=now() + timedelta(days=30), live=True, currency="USD",
    )
    item = Item.objects.create(event=event, name="VIP", default_price=Decimal("100.00"), admission=True)
    quota = Quota.objects.create(event=event, name="VIP", size=1)
    quota.items.add(item)
    return event, item, quota


def make_order(env, code, status=Order.STATUS_PENDING, expires_in=timedelta(minutes=30), ref="INV1"):
    event, item, quota = env
    order = Order.objects.create(
        code=code, event=event, email="buyer@example.org", status=status, datetime=now(),
        expires=now() + expires_in, total=Decimal("100.00"),
        sales_channel=event.organizer.sales_channels.get(identifier="web"),
    )
    OrderPosition.objects.create(order=order, item=item, variation=None, price=Decimal("100.00"), positionid=1)
    payment = order.payments.create(provider="bitpay", state=OrderPayment.PAYMENT_STATE_CREATED, amount=order.total)
    ReferencedBitPayObject.objects.create(order=order, payment=payment, reference=ref)
    return order, payment


def invoice(status, inv="INV1"):
    return {"id": inv, "status": status, "amount": "100.00", "price": 100.0, "currency": "USD"}


def run(fake, order, payment, status, inv="INV1"):
    fake.invoices[inv] = invoice(status, inv)
    r = views.process_invoice(order, payment, inv)
    order.refresh_from_db()
    payment.refresh_from_db()
    return r


def test_paid_is_not_final_and_holds_the_order(env, fake):
    order, payment = make_order(env, "PAID1")
    r = run(fake, order, payment, "paid")
    assert r.status_code == 200
    assert order.status == Order.STATUS_PENDING
    assert payment.state == OrderPayment.PAYMENT_STATE_PENDING
    assert order.expires >= now() + timedelta(hours=23)
    assert order.all_logentries().filter(action_type="pretix_bitpay.order.held").count() == 1


@pytest.mark.parametrize("final", ["confirmed", "complete"])
def test_confirmed_or_complete_marks_paid(env, fake, final):
    order, payment = make_order(env, "CONF1")
    run(fake, order, payment, "paid")
    run(fake, order, payment, final)
    assert payment.state == OrderPayment.PAYMENT_STATE_CONFIRMED
    assert order.status == Order.STATUS_PAID


def test_lightning_goes_straight_to_confirmed(env, fake):
    order, payment = make_order(env, "LN001")
    run(fake, order, payment, "confirmed")
    assert order.status == Order.STATUS_PAID


@pytest.mark.parametrize("bad", ["expired", "invalid"])
def test_expired_or_invalid_fails_the_payment(env, fake, bad):
    order, payment = make_order(env, "FAIL1")
    run(fake, order, payment, bad)
    assert payment.state == OrderPayment.PAYMENT_STATE_FAILED
    assert order.status == Order.STATUS_PENDING   # the order itself expires on its own schedule


def test_invalid_after_confirmation_records_an_external_refund(env, fake):
    order, payment = make_order(env, "REV01")
    run(fake, order, payment, "confirmed")
    assert order.status == Order.STATUS_PAID
    run(fake, order, payment, "invalid")
    assert payment.state == OrderPayment.PAYMENT_STATE_FAILED
    assert order.refunds.filter(source=OrderRefund.REFUND_SOURCE_EXTERNAL).count() == 1


def test_paid_after_the_seats_are_gone_keeps_no_ticket(env, fake):
    # The only seat is sold to someone else, and this order has already expired.
    other, other_pay = make_order(env, "OTHER", ref="INV2")
    run(fake, other, other_pay, "confirmed", inv="INV2")
    assert other.status == Order.STATUS_PAID
    order, payment = make_order(env, "LATE1", status=Order.STATUS_EXPIRED, expires_in=-timedelta(hours=1))
    r = run(fake, order, payment, "confirmed")
    assert r.status_code == 200
    assert order.status == Order.STATUS_EXPIRED
    assert payment.state == OrderPayment.PAYMENT_STATE_CONFIRMED
    assert order.all_logentries().filter(action_type="pretix_bitpay.payment.quota_exceeded").count() == 1


def test_paid_after_the_seats_are_gone_notifies(env, fake):
    other, other_pay = make_order(env, "OTHER", ref="INV2")
    run(fake, other, other_pay, "confirmed", inv="INV2")
    order, payment = make_order(env, "LATE2", status=Order.STATUS_EXPIRED, expires_in=-timedelta(hours=1))
    run(fake, order, payment, "confirmed")
    logentry = order.all_logentries().get(action_type="pretix_bitpay.payment.quota_exceeded")
    types = get_all_notification_types(order.event)
    assert "pretix_bitpay.payment.quota_exceeded" in types
    n = types["pretix_bitpay.payment.quota_exceeded"].build_notification(logentry)
    assert "LATE2" in n.title
    assert "/orders/LATE2/" in n.url


def test_webhook_rejects_malformed_bodies(env, fake, client):
    for body in ("not json", "[]", json.dumps({"data": "x"})):
        r = client.post("/rodeo/rodeo/bitpay/webhook/", body, content_type="application/json")
        assert r.status_code == 400


def test_webhook_never_trusts_the_status_in_the_body(env, fake, client):
    order, payment = make_order(env, "SPOOF")
    fake.invoices["INV1"] = invoice("new")
    body = json.dumps({"data": {"id": "INV1", "status": "complete"}, "event": {"name": "invoice_completed"}})
    r = client.post("/rodeo/rodeo/bitpay/webhook/", body, content_type="application/json")
    assert r.status_code == 200
    order.refresh_from_db()
    assert order.status == Order.STATUS_PENDING


def test_webhook_unknown_invoice(env, fake, client):
    r = client.post("/rodeo/rodeo/bitpay/webhook/", json.dumps({"id": "NOPE"}), content_type="application/json")
    assert r.status_code == 200
