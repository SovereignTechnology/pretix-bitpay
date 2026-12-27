import json
from django.dispatch import receiver
from django.template.loader import get_template
from django.utils.translation import gettext_lazy as _
from pretix.base.logentrytypes import OrderLogEntryType, log_entry_types
from pretix.base.signals import (
    logentry_display,
    register_notification_types,
    register_payment_providers,
    requiredaction_display,
)

from .alerts import ALERT, reason_text


@receiver(register_payment_providers, dispatch_uid="payment_bitpay")
def register_payment_provider(sender, **kwargs):
    from .payment import BitPay

    return BitPay


@receiver(signal=logentry_display, dispatch_uid="bitpay_logentry_display")
def pretixcontrol_logentry_display(sender, logentry, **kwargs):
    if logentry.action_type != "pretix_bitpay.event":
        return

    data = json.loads(logentry.data)
    event_type = data.get("event", {}).get("name", "?")
    return _("BitPay reported an event: {}").format(event_type)


@receiver(signal=requiredaction_display, dispatch_uid="bitpay_requiredaction_display")
def pretixcontrol_action_display(sender, action, request, **kwargs):
    if not action.action_type.startswith("pretix_bitpay"):
        return

    data = json.loads(action.data)

    if action.action_type == "pretix_bitpay.refund":
        template = get_template("pretix_bitpay/action_refund.html")
    elif action.action_type == "pretix_bitpay.overpaid":
        template = get_template("pretix_bitpay/action_overpaid.html")

    ctx = {"data": data, "event": sender, "action": action}
    return template.render(ctx, request)


@log_entry_types.new_from_dict(
    {
        "pretix_bitpay.order.held": _(
            "The payment has been seen but is not final yet; the order is held until it confirms."
        ),
    }
)
class BitPayOrderLogEntryType(OrderLogEntryType):
    pass


@log_entry_types.new()
class BitPayAlertLogEntryType(OrderLogEntryType):
    action_type = ALERT

    def display(self, logentry, data):
        return str(reason_text(data))


@receiver(register_notification_types, dispatch_uid="bitpay_notification_types")
def register_bitpay_notification_types(sender, **kwargs):
    # Money that arrived without becoming a ticket needs a person, so it is a notification an
    # organizer can subscribe to (Account -> Notifications), not just a log line.
    from pretix.base.notifications import ParametrizedOrderNotificationType

    class AlertNotificationType(ParametrizedOrderNotificationType):
        def build_notification(self, logentry):
            n = super().build_notification(logentry)
            data = logentry.parsed_data
            n.detail = str(reason_text(data))
            if data.get("received"):
                n.add_attribute(_("Received"), data["received"])
            if data.get("invoice"):
                n.add_attribute(_("Invoice ID"), data["invoice"])
            return n

    return [
        AlertNotificationType(
            sender,
            ALERT,
            _("Crypto payment received that needs a look (no ticket, late, or twice)"),
            _("Order {order.code}: a crypto payment needs a look"),
        )
    ]
