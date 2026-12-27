"""
Eleven buyers in each shop, paid over regtest through BTCPay. "new" must account for every coin; "old"
shows what each case did before (and that this test would notice).
"""
import html
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import psycopg2
import requests

BTCPAY = "http://127.0.0.1:23000"
LOGIN = ("admin@example.org", "Test-only-0123456789")
ALERT = "pretix_bitpay.payment.quota_exceeded"
failed = []
pool = ThreadPoolExecutor(12)
started = time.time()


def say(text):
    print(f"[{time.time() - started:5.0f}s] {text}")


def check(what, ok, seen=""):
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"   (seen: {seen})"))
    if not ok:
        failed.append(what)


def wait(what, probe, seconds=30):
    end = time.time() + seconds
    while True:
        value = probe()
        if value or time.time() > end:
            check(what, bool(value), "nothing")
            return value
        time.sleep(0.3)


def each(f, things):
    return list(pool.map(f, things))


def hidden(page):
    """The hidden fields of the page's forms (the CSRF token among them)."""
    tags = [dict(re.findall(r'([\w-]+)="([^"]*)"', tag)) for tag in re.findall(r"<input\b[^>]*>", page)]
    return {t["name"]: html.unescape(t.get("value", "")) for t in tags if t.get("type") == "hidden" and t.get("name")}


def rpc(method, *params, wallet="/wallet/e2e"):
    r = requests.post(f"http://127.0.0.1:43782{wallet}", auth=("e2e", "e2e"), json={"method": method, "params": params}).json()
    assert not r.get("error"), (method, r["error"])
    return r["result"]


def mine(n=1):
    rpc("generatetoaddress", n, rpc("getnewaddress"))


def api(method, path, body=None, auth=LOGIN):
    r = requests.request(method, f"{BTCPAY}/api/v1{path}", json=body, auth=auth)
    assert r.ok, (method, path.split("/")[-1], r.status_code, r.text[:300])
    return r.json() if r.text else None


class Shop:
    def __init__(self, name, port):
        self.name, self.url = name, f"http://127.0.0.1:{port}"
        self.event = self.url + "/rodeo/2027"
        self.db = f"host=127.0.0.1 user=postgres dbname=shop_{name}"
        self.team = requests.Session()
        self.buyers = {}

    def sql(self, query, *args):
        with psycopg2.connect(self.db) as c, c.cursor() as cur:
            cur.execute(query, args)
            return cur.fetchall() if cur.description else None

    def login(self):
        page = self.team.get(self.url + "/control/login").text
        r = self.team.post(self.url + "/control/login", {**hidden(page), "email": "team@example.org", "password": "a-long-enough-dummy"})
        assert r.ok and "/login" not in r.url, "team login"

    def cash(self, code):
        """The team's button "Mark as paid"."""
        url = f"{self.url}/control/event/rodeo/2027/orders/{code}/transition"
        page = self.team.get(url, params={"status": "p"}).text
        r = self.team.post(url, {**hidden(page), "status": "p", "amount": "21.00", "payment_date": time.strftime("%Y-%m-%d")})
        assert r.ok and self.order(code)[0] == "p", "mark as paid"

    def order(self, code):
        """status, states of its payments, what the team was told"""
        (pk, status), = self.sql("SELECT id, status FROM pretixbase_order WHERE code = %s", code)
        states = [s for s, in self.sql("SELECT state FROM pretixbase_orderpayment WHERE order_id = %s ORDER BY local_id", pk)]
        told = [json.loads(d) for d, in self.sql("SELECT data FROM pretixbase_logentry WHERE action_type = %s AND object_id = %s ORDER BY id", ALERT, pk)]
        return status, states, [t.get("reason", "(told)") for t in told]

    def no_late_payments(self):
        """As in the shop of 2027. Through pretix, which has its settings in Redis too."""
        subprocess.run([sys.executable, "-m", "pretix", "shell", "-c", "from django_scopes import scopes_disabled; from pretix.base.models import Event\n"
                        "with scopes_disabled(): Event.objects.get(slug='2027').settings.set('payment_term_accept_late', False)"],
                       cwd=f"{os.environ['W']}/{self.name}", check=True, capture_output=True, timeout=60,
                       env={**os.environ, "PYTHONPATH": f"{os.environ['W']}/plugin-{self.name}", "PRETIX_CONFIG_FILE": f"{os.environ['W']}/{self.name}/pretix.cfg"})

    def held(self, code):
        return self.sql("SELECT expires > now() + interval '23 hours' FROM pretixbase_order WHERE code = %s", code)[0][0]

    def page(self, code):
        (secret,), = self.sql("SELECT secret FROM pretixbase_order WHERE code = %s", code)
        s = self.buyers.setdefault(code, requests.Session())
        return s, f"{self.event}/order/{code}/{secret}/"

    def pay(self, code):
        """The buyer's clicks up to BTCPay's page; the id of the invoice, or None if the shop makes none."""
        before = self.invoices(code)
        s, url = self.page(code)
        page = s.get(url + "pay/change")
        r = s.post(url + "pay/change", {**hidden(page.text), "payment": "bitpay"})
        if "/confirm" in r.url:
            s.post(r.url, hidden(r.text), allow_redirects=False)
        new = [i for i in self.invoices(code) if i not in before]
        if not new:
            alerts = re.findall(r'<div class="alert alert-(?:danger|warning)[^>]*>(.*?)</div>', s.get(url).text, re.S)
            say(f"{self.name} {code}: no invoice: {[' '.join(re.sub('<[^>]*>', ' ', a).split())[:120] for a in alerts]}")
        return new[0] if new else None

    def invoices(self, code):
        return [r for r, in self.sql(
            "SELECT r.reference FROM pretix_bitpay_referencedbitpayobject r JOIN pretixbase_order o ON o.id = r.order_id WHERE o.code = %s ORDER BY r.id", code)]

    def webhook(self, invoice):
        return requests.post(self.event + "/bitpay/webhook/", json={"id": invoice}).status_code


new, old = shops = [Shop("new", 8401), Shop("old", 8402)]
runs = {s.name: open(f"{os.environ['W']}/{s.name}/plugin").read().split() for s in shops}
say("plugins: " + ", ".join(f"{name} {version}" for name, (version, _) in runs.items()))
assert all(f"/plugin-{name}/" in path for name, (_, path) in runs.items()) and runs["new"][0] != runs["old"][0], runs

# --- BTCPay, as the shop's: one confirmation, a wallet, the legacy API paired from pretix ----------------
rpc("createwallet", "e2e", wallet="/")
mine(101)
wait("BTCPay is in sync with bitcoind", lambda: requests.get(BTCPAY + "/api/v1/health").json().get("synchronized"), 120)
api("POST", "/users", {"email": LOGIN[0], "password": LOGIN[1], "isAdministrator": True}, auth=None)
settings = {"name": "Rodeo", "defaultCurrency": "USD", "speedPolicy": "MediumSpeed", "invoiceExpiration": 100, "monitoringExpiration": 86400}
store = api("POST", "/stores", settings)["id"]
api("PUT", f"/stores/{store}/rates/configuration/primary", {"isCustomScript": True, "effectiveScript": "BTC_USD = 100000;", "spread": "0"})
api("POST", f"/stores/{store}/payment-methods/BTC-CHAIN/wallet/generate", {"savePrivateKeys": True})
web = requests.Session()
r = web.post(BTCPAY + "/login", {**hidden(web.get(BTCPAY + "/login").text), "Email": LOGIN[0], "Password": LOGIN[1], "Method": "Password"})
assert "/login" not in r.url, "BTCPay login"
for shop in shops:
    shop.login()
    r = shop.team.get(f"{shop.url}/control/event/rodeo/2027/bitpay/connect/", params={"url": BTCPAY}, allow_redirects=False)
    assert "pairingCode=" in r.headers.get("Location", ""), "pairing starts"
    page = web.get(r.headers["Location"])
    r = web.post(BTCPAY + "/api-access-request", {**hidden(page.text), "StoreId": store})
    assert r.ok and "Pairing is successful" in r.text, ("pairing", r.status_code)


def send(invoice, part="1"):
    prompt, = [m for m in api("GET", f"/stores/{store}/invoices/{invoice}/payment-methods") if m["paymentMethodId"] == "BTC-CHAIN"]
    rpc("sendtoaddress", prompt["destination"], str((Decimal("0.00021") * Decimal(part)).quantize(Decimal("1e-8"))))


def status(invoice):
    i = api("GET", f"/stores/{store}/invoices/{invoice}")
    return i["status"], i["additionalStatus"]


def both(f):
    return each(f, shops)


# --- in time ---------------------------------------------------------------------------------------------
first = ("GOOD1", "RETRY", "CASH1", "OVER1", "AGAIN", "LOCK1", "LATE1", "LATE2", "PART1", "PART2")
inv = dict(zip([(s, c) for s in shops for c in first], each(lambda x: x[0].pay(x[1]), [(s, c) for s in shops for c in first])))
check("every buyer gets an invoice", all(inv.values()), inv)
opened = time.time()
second = {s: s.pay("RETRY") for s in shops}
check('"Re-try payment" makes a second invoice while nothing has been sent', all(second.values()))
both(lambda s: s.cash("CASH1"))
for s in shops:
    for code, part in (("GOOD1", "1"), ("RETRY", "1"), ("CASH1", "1"), ("OVER1", "1.5"), ("AGAIN", "1"), ("LOCK1", "1"), ("PART1", "0.5")):
        send(inv[s, code], part)
say(f"seen by bitcoind, {time.time() - opened:.0f} s after the invoices")
for code in ("GOOD1", "OVER1", "AGAIN", "LOCK1"):
    wait(f"{code}: seen, 0 confirmations: pending and held, no ticket", lambda: new.order(code)[:2] == ("n", ["pending"]) and new.held(code))
wait("RETRY: the first invoice was given up in pretix, its money still counts: pending", lambda: new.order("RETRY")[:2] == ("n", ["pending", "created"]))
s, url = new.page("GOOD1")
check("GOOD1: the buyer is not asked to pay again", "/pay/change" not in s.get(url).text)
check("RETRY: no third invoice while the first one confirms", new.pay("RETRY") is None)
for s in shops:
    send(second[s])

# pretix's locks are taken by somebody else when LOCK1 confirms. pretix needs them only for an order that has
# run out and takes its place back, which it may only do where late payments are accepted.
locks = []
for s in shops:
    s.sql("UPDATE pretixbase_order SET status = 'e', expires = now() - interval '1 minute' WHERE code = 'LOCK1'")
    c = psycopg2.connect(s.db)
    for table, space in (("pretixbase_event", 1), ("pretixbase_quota", 2)):
        c.cursor().execute(f"SELECT pg_advisory_lock((id << 16) | {space}) FROM {table}")
    locks.append(c)
wait("RETRY: BTCPay has seen the second payment too", lambda: all(status(second[s])[0] == "Processing" for s in shops))
mine()
wait("LOCK1: settled in BTCPay", lambda: all(status(inv[s, "LOCK1"])[0] == "Settled" for s in shops))
answer = new.webhook(inv[new, "LOCK1"])
check("LOCK1: pretix is busy, so BTCPay is told to try again", answer == 503, answer)
time.sleep(4)       # BTCPay's own two calls have waited for the lock and given up by now
check("LOCK1: and nothing is half done", new.order("LOCK1") == ("e", ["pending"], []), new.order("LOCK1"))
for c in locks:
    c.close()
both(lambda s: s.webhook(inv[s, "LOCK1"]))
check("LOCK1: the next try makes the ticket", new.order("LOCK1") == ("p", ["confirmed"], []), new.order("LOCK1"))

wait("GOOD1: ticket, nothing to tell", lambda: new.order("GOOD1") == ("p", ["confirmed"], []))
# the third entry is from the attempt above that got no invoice
wait("RETRY: ticket from the first invoice, the second is told", lambda: new.order("RETRY") == ("p", ["confirmed", "confirmed", "created"], ["twice"]))
wait("CASH1: bitcoin after cash is told", lambda: new.order("CASH1")[2] == ["twice"])
wait("OVER1: ticket, and the difference is told", lambda: new.order("OVER1") == ("p", ["confirmed"], ["over"]))
wait("AGAIN: ticket", lambda: new.order("AGAIN") == ("p", ["confirmed"], []))
for s in shops:
    send(inv[s, "AGAIN"])
wait("AGAIN: a second payment to a settled invoice is told", lambda: new.order("AGAIN") == ("p", ["confirmed"], ["over"]))

# --- too late ----------------------------------------------------------------------------------------------
both(lambda s: s.no_late_payments())
# From here on no block is mined: SLOW1 is seen and never confirmed. Ten minutes is the least that BTCPay's
# settings take for giving up on that; one minute needs its database.
api("PUT", f"/stores/{store}", {**settings, "invoiceExpiration": 60, "monitoringExpiration": 600})
with psycopg2.connect("host=127.0.0.1 user=postgres dbname=btcpay") as c, c.cursor() as cur:
    cur.execute('SELECT "StoreBlob"::text FROM "Stores" WHERE "Id" = %s', (store,))
    blob = json.loads(cur.fetchone()[0])
    key, = [k for k in blob if k.lower() == "monitoringexpiration"]
    cur.execute('UPDATE "Stores" SET "StoreBlob" = %s WHERE "Id" = %s', (json.dumps({**blob, key: 1}), store))
slow = {s: s.pay("SLOW1") for s in shops}
slow_since = time.time()
for s in shops:
    send(slow[s])
wait("SLOW1: seen", lambda: new.order("SLOW1")[:2] == ("n", ["pending"]))

say("waiting for the invoices to run out")
late = ("LATE1", "LATE2", "PART1", "PART2")
wait("the unpaid invoices run out", lambda: all(status(inv[s, c])[0] == "Expired" for s in shops for c in late), 130)
wait("PART1: half in time: failed, and told", lambda: new.order("PART1") == ("n", ["failed"], ["part"]))
wait("LATE1: nothing sent, so nothing told", lambda: new.order("LATE1") == ("n", ["failed"], []))
for s in shops:
    s.sql("UPDATE pretixbase_order SET status = 'e', expires = now() - interval '1 minute' WHERE code = 'LATE2'")
    for code, part in (("LATE1", "1"), ("LATE2", "1"), ("PART2", "0.5")):
        send(inv[s, code], part)
wait("LATE1: all of it, late: no ticket, the place is held, and told", lambda: new.order("LATE1") == ("n", ["pending"], ["late"]) and new.held("LATE1"))
wait("LATE2: late, for an expired order: told", lambda: new.order("LATE2") == ("e", ["pending"], ["late"]))
wait("PART2: half, late: told", lambda: new.order("PART2") == ("n", ["failed"], ["part"]))
wait("LATE1: BTCPay calls it paid late", lambda: status(inv[new, "LATE1"]) == ("Expired", "PaidLate"))
s, url = new.page("LATE1")
check("LATE1: the buyer is not asked to pay again", "/pay/change" not in s.get(url).text)
for s in shops:
    for code in ("LATE1", "LATE2"):
        api("POST", f"/stores/{store}/invoices/{inv[s, code]}/status", {"status": "Settled"})
wait('LATE1: "Mark as settled" in BTCPay sends the ticket', lambda: new.order("LATE1") == ("p", ["confirmed"], ["late"]))
wait("LATE2: settled without extending the order: told that there is no ticket", lambda: new.order("LATE2") == ("e", ["confirmed"], ["late", "no_seat"]))
wait("SLOW1: BTCPay gives up", lambda: all(status(slow[s])[0] == "Invalid" for s in shops), 150)
wait("SLOW1: seen but never confirmed: told", lambda: new.order("SLOW1") == ("n", ["failed"], ["unconfirmed"]))
say(f"SLOW1 took {time.time() - slow_since:.0f} s")

# --- all of it again, eight at a time -------------------------------------------------------------------------
codes = first + ("SLOW1",)
before = {c: new.order(c) for c in codes}
answers = each(new.webhook, [i for c in codes for i in new.invoices(c)] * 8)
check("every webhook again, eight times, at once: all accepted", set(answers) == {200}, set(answers))
check("and nothing changes", {c: new.order(c) for c in codes} == before)
told = sum(len(new.order(c)[2]) for c in codes)
mails = new.sql("SELECT count(*) FROM pretixbase_outgoingmail WHERE \"to\"::text LIKE '%%team@example.org%%' AND subject LIKE '%%needs a look%%'")[0][0]
check(f"one mail to the team for each of the {told} messages", mails == told, mails)

print(f"\n{'order':8}{'with the fix':58}before")
words = {"p": "paid", "n": "unpaid", "e": "expired", "c": "canceled"}
row = {}
for c in codes:
    row[c] = [f"{words[o]}; payments {'+'.join(p)}; told: {', '.join(t) or '-'}" for o, p, t in (new.order(c), old.order(c))]
    print(f"{c:8}{row[c][0]:58}{row[c][1]}")
silent = [c for c in codes if not old.order(c)[2] and (new.order(c)[2] or new.order(c)[0] != old.order(c)[0])]
print("money that the old plugin said nothing about:", ", ".join(silent))
check("the old plugin fails where it did in 2026 (else this test proves nothing)", {"RETRY", "CASH1", "LOCK1", "LATE1", "PART1", "PART2"} <= set(silent), silent)
say(f"{len(failed)} failed")
sys.exit(1 if failed else 0)
