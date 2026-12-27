from datetime import timedelta
from decimal import Decimal
from django.utils.timezone import now
from django_scopes import scopes_disabled
from pretix.base.models import *

with scopes_disabled():
    org = Organizer.objects.create(name="Rodeo", slug="rodeo", plugins="pretix_bitpay")
    ev = Event.objects.create(organizer=org, slug="2027", name="Rodeo", currency="USD", live=True, date_from=now() + timedelta(days=60), plugins="pretix_bitpay")
    # late payments are accepted until drive.py has done LOCK1, and then no longer, as in the shop of 2027
    for k, v in {"payment_bitpay__enabled": True, "payment_term_mode": "minutes", "payment_term_minutes": 45, "payment_term_accept_late": True}.items():
        ev.settings.set(k, v)
    item = Item.objects.create(event=ev, name="Regular entry", default_price=Decimal("21.00"), admission=True)
    Quota.objects.create(event=ev, name="Regular", size=100).items.add(item)
    user = User.objects.create_user("team@example.org", "a-long-enough-dummy")
    team = Team.objects.create(organizer=org, name="Team", all_events=True, all_event_permissions=True, all_organizer_permissions=True)
    team.members.add(user)
    # as in the live shop: the one switch for "paid, but no seats left"
    NotificationSetting.objects.create(user=user, event=None, method="mail", enabled=True, action_type="pretix_bitpay.payment.quota_exceeded")
    for code in ("GOOD1", "RETRY", "CASH1", "OVER1", "AGAIN", "LOCK1", "LATE1", "LATE2", "PART1", "PART2", "SLOW1"):
        o = Order.objects.create(event=ev, code=code, email="buyer@example.org", status="n", datetime=now(), expires=now() + timedelta(minutes=45), total=Decimal("21.00"),
                                 sales_channel=org.sales_channels.get(identifier="web"), locale="en")
        OrderPosition.objects.create(order=o, item=item, variation=None, price=Decimal("21.00"), positionid=1)
    print("SHOP OK")
