"""
Every call to BTCPay carries a timeout (SovTech, 2026-10-29).

pretix runs a few sync gunicorn workers and each BTCPay call happens inside a web request. Without
a timeout, a BTCPay that stops answering holds a worker until gunicorn kills it (30 s), and two
such calls stall the whole shop. These tests pin:

1. The client's session sends `timeout=BTCPAY_TIMEOUT` on every request.
2. A timeout while creating the invoice reaches the buyer as a PaymentException (the existing
   "trouble communicating" message), not a 500.
3. The pairing view treats a timeout like a refused connection: an error message and a redirect,
   not a 500 (it used to catch only ConnectionError).

No test touches the network: HTTPAdapter.send records what it was given and raises ReadTimeout.
"""
from datetime import timedelta
from decimal import Decimal

import pytest
import requests
from btcpay import crypto
from django.contrib.messages.storage.fallback import FallbackStorage
from django.test import RequestFactory
from django.utils.timezone import now
from pretix.base.models import Event, Item, Order, OrderPayment, OrderPosition, Organizer, Quota
from pretix.base.payment import PaymentException

from pretix_bitpay import views
from pretix_bitpay.payment import BTCPAY_TIMEOUT, BitPay


@pytest.fixture
def sent(monkeypatch):
    calls = []

    def send(self, request, **kwargs):
        calls.append(kwargs)
        raise requests.exceptions.ReadTimeout("simulated: BTCPay did not answer")

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    return calls


@pytest.fixture
def event(db):
    o = Organizer.objects.create(name="Rodeo", slug="rodeo")
    ev = Event.objects.create(
        organizer=o, name="Rodeo", slug="rodeo", plugins="pretix_bitpay",
        date_from=now() + timedelta(days=30), live=True, currency="USD",
    )
    ev.settings.set("payment_bitpay_url", "https://btcpay.invalid")
    ev.settings.set("payment_bitpay_pem", crypto.generate_privkey())
    ev.settings.set("payment_bitpay_token", "merchant-token")
    return ev


def test_client_session_sends_the_timeout(event, sent):
    with pytest.raises(requests.exceptions.ReadTimeout):
        BitPay(event).client.create_invoice({"price": 1.0, "currency": "USD"})
    assert len(sent) == 1
    assert sent[0]["timeout"] == BTCPAY_TIMEOUT


def test_invoice_timeout_is_a_payment_exception(event, sent):
    item = Item.objects.create(event=event, name="VIP", default_price=Decimal("100.00"), admission=True)
    quota = Quota.objects.create(event=event, name="VIP", size=10)
    quota.items.add(item)
    order = Order.objects.create(
        code="TMOUT", event=event, email="buyer@example.org", status=Order.STATUS_PENDING,
        datetime=now(), expires=now() + timedelta(minutes=30), total=Decimal("100.00"),
        sales_channel=event.organizer.sales_channels.get(identifier="web"),
    )
    OrderPosition.objects.create(order=order, item=item, variation=None, price=Decimal("100.00"), positionid=1)
    payment = order.payments.create(provider="bitpay", state=OrderPayment.PAYMENT_STATE_CREATED, amount=order.total)

    request = RequestFactory().get("/")
    request.session = {}
    with pytest.raises(PaymentException):
        BitPay(event).execute_payment(request, payment)
    assert [c["timeout"] for c in sent] == [BTCPAY_TIMEOUT]


class AllowedUser:
    is_authenticated = True

    def has_event_permission(self, *args, **kwargs):
        return True


def test_pairing_timeout_is_a_message_not_a_500(event, sent):
    event.settings.delete("payment_bitpay_token")
    request = RequestFactory().get("/", {"url": "https://btcpay.invalid"})
    request.user = AllowedUser()
    request.organizer = event.organizer
    request.event = event
    request.session = {}
    request._messages = FallbackStorage(request)

    response = views.auth_start(request, organizer=event.organizer.slug, event=event.slug)

    assert response.status_code == 302
    assert [c["timeout"] for c in sent] == [BTCPAY_TIMEOUT]
    assert not event.settings.payment_bitpay_token
    assert [str(m) for m in request._messages] == ["Communication with BitPay was not successful."]
