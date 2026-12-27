#!/bin/bash
# The plugin against the real thing: bitcoind (regtest), NBXplorer and BTCPay Server as published, and two pretix shops on PostgreSQL
# and Redis: "new" with this checkout, "old" with the plugin of commit $OLD. Buyers, the team and BTCPay all go over HTTP.
# As root, in a throwaway Debian 12 or 13 guest with a network, from the top of the checkout: bash tests/e2e/run.sh
set -u
PRETIX=2026.9.5 OLD=${OLD:-7dc1eb4}
# btcpayserver/btcpayserver:2.5.1, and the two that its own tests use with it (BTCPayServer.Tests/docker-compose.yml)
BTCPAY=sha256:c6178386d7db352c457f401e1e593b41487049c29cb8ce2f59db2585dbba1891
NBX=sha256:9f5734ba168014a248f108f645f7dfa55e0f69aed0b238a7cc93854ea9b1ff69
BITCOIN=sha256:5cdbb73b968deac3bde382c93b4e25b4a64f36ac5e2ac35759f63005afb9c5dc
die() { echo "SETUP FAILED: $*" >&2; for f in "$W"/log/*; do echo "== $f"; tail -n 12 "$f" | sed -E 's/[A-Za-z0-9+\/]{30,}/(long)/g' | cut -c1-220; done >&2; exit 1; }
[ "$(id -u)" = 0 ] || { echo "root, in a throwaway guest" >&2; exit 1; }
H=$(cd "$(dirname "$0")" && pwd) R=$PWD W=/root/e2e; export H W LC_ALL=C.UTF-8 DEBIAN_FRONTEND=noninteractive
mkdir -p "$W/log" "$W/img"
step() { echo "[$(date +%T)] $*"; }
# Nothing may outlive this script: a CI job lasts as long as anything still holds its output.
stop() { kill $(jobs -p) $(cat "$W/bitcoin/regtest/bitcoind.pid" "$W/redis.pid" 2>/dev/null); [ -z "${C:-}" ] || pg_ctlcluster "$C" main stop -m immediate; }
trap 'stop >/dev/null 2>&1' EXIT

step "installing"
( python3 "$H/pull.py" btcpayserver/btcpayserver $BTCPAY "$W/img/btcpay" app usr/share/dotnet ) >"$W/log/pull1" 2>&1 & p1=$!
( python3 "$H/pull.py" nicolasdorier/nbxplorer $NBX "$W/img/nbx" app usr/share/dotnet ) >"$W/log/pull2" 2>&1 & p2=$!
( python3 "$H/pull.py" btcpayserver/bitcoin $BITCOIN "$W/img/bitcoin" opt usr/local/bin ) >"$W/log/pull3" 2>&1 & p3=$!
(   apt-get -qq update && ICU=$(apt-cache pkgnames libicu | grep -xE 'libicu[0-9]+' | sort -V | tail -1) && [ -n "$ICU" ] \
        && apt-get -qq install -y git curl python3-venv python3-dev gcc gettext libpq-dev libxml2-dev libxslt1-dev libffi-dev tzdata "$ICU" postgresql redis-server ) >"$W/log/apt" 2>&1 || die apt
python3 -m venv "$W/v" && "$W/v/bin/pip" -q install "pretix==$PRETIX" btcpay-python==1.3.0 waitress whitenoise >"$W/log/pip" 2>&1 || die pip
git clone -q https://github.com/SovereignTechnology/pretix-bitpay.git "$W/src-old" 2>"$W/log/clone" && git -C "$W/src-old" checkout -q "$OLD" || die clone
mkdir "$W/src-new" && cp -r "$R/pretix_bitpay" "$R/pyproject.toml" "$R"/*.rst "$R/LICENSE" "$R/MANIFEST.in" "$R/setup.py" "$W/src-new/" 2>/dev/null
for s in new old; do "$W/v/bin/pip" -q install --no-deps --target "$W/plugin-$s" "$W/src-$s" >"$W/log/plugin-$s" 2>&1 || die "plugin $s"; done
wait $p1 && wait $p2 && wait $p3 || die images

step "starting"
C=$(pg_lsclusters -h | awk '{print $1; exit}')          # no passwords and no promise to keep anything: a throwaway guest
printf '%s\n' 'local all all trust' 'host all all 127.0.0.1/32 trust' > "/etc/postgresql/$C/main/pg_hba.conf"
printf '%s\n' "listen_addresses = '127.0.0.1'" 'port = 5432' 'max_connections = 300' 'fsync = off' 'synchronous_commit = off' 'full_page_writes = off' > "/etc/postgresql/$C/main/conf.d/test.conf"
pg_ctlcluster "$C" main restart >"$W/log/postgresql" 2>&1 </dev/null || die postgresql
redis-server --port 6390 --bind 127.0.0.1 --save '' --appendonly no --dir "$W" --pidfile "$W/redis.pid" --daemonize yes >/dev/null || die redis
B=$(find "$W/img/bitcoin" -type f -name bitcoind | head -1); chmod +x "$B"; mkdir -p "$W/bitcoin"
"$B" -regtest -datadir="$W/bitcoin" -server -rpcuser=e2e -rpcpassword=e2e -rpcport=43782 -port=39388 -bind=127.0.0.1 -whitelist=127.0.0.1 -fallbackfee=0.0002 -listenonion=0 -daemonwait >"$W/log/bitcoind" 2>&1 || die bitcoind
PG="User ID=postgres;Host=127.0.0.1;Port=5432;Include Error Detail=true"
(   cd "$W/img/nbx/app"; export DOTNET_ROOT=$W/img/nbx/usr/share/dotnet NBXPLORER_NETWORK=regtest NBXPLORER_CHAINS=btc NBXPLORER_NOAUTH=1 NBXPLORER_BIND=127.0.0.1:32838 NBXPLORER_DATADIR=$W/nbxdata \
        NBXPLORER_BTCRPCURL=http://127.0.0.1:43782/ NBXPLORER_BTCNODEENDPOINT=127.0.0.1:39388 NBXPLORER_BTCRPCUSER=e2e NBXPLORER_BTCRPCPASSWORD=e2e NBXPLORER_POSTGRES="$PG;Database=nbxplorer"
    mkdir -p "$NBXPLORER_DATADIR"; exec "$DOTNET_ROOT/dotnet" NBXplorer.dll ) >"$W/log/nbxplorer" 2>&1 &
(   cd "$W/img/btcpay/app"; export DOTNET_ROOT=$W/img/btcpay/usr/share/dotnet LC_ALL=C.UTF-8 BTCPAY_NETWORK=regtest BTCPAY_CHAINS=btc BTCPAY_BIND=127.0.0.1 BTCPAY_PORT=23000 BTCPAY_DATADIR=$W/btcpaydata \
        BTCPAY_BTCEXPLORERURL=http://127.0.0.1:32838/ BTCPAY_POSTGRES="$PG;Database=btcpay" BTCPAY_DISABLESSRFPROTECTION=true BTCPAY_UPDATEURL=
    mkdir -p "$BTCPAY_DATADIR"; exec "$DOTNET_ROOT/dotnet" BTCPayServer.dll ) >"$W/log/btcpay" 2>&1 &
shop() {   # NAME PORT REDIS-DB
    export PYTHONPATH=$W/plugin-$1 PRETIX_CONFIG_FILE=$W/$1/pretix.cfg SHOP=$1; mkdir -p "$W/$1/data" "$W/$1/mail"
    cd "$W/$1" || return 1       # pretix puts the current folder first on Python's path: from the checkout, both shops would run its plugin
    printf '%s\n' '[pretix]' "instance_name=$1" "url=http://127.0.0.1:$2" "datadir=$W/$1/data" allow_http_to_private_networks=true '[database]' backend=postgresql "name=shop_$1" user=postgres host=127.0.0.1 port=5432 \
        '[redis]' "location=redis://127.0.0.1:6390/$3" sessions=true > "$W/$1/pretix.cfg"
    psql -qX -h 127.0.0.1 -U postgres -c "CREATE DATABASE shop_$1" && "$W/v/bin/python" -m pretix migrate >"$W/log/migrate-$1" 2>&1 \
        && "$W/v/bin/python" -m pretix shell -c "$(cat "$H/shop.py")" 2>&1 | tee "$W/log/shop-$1" | grep -q '^SHOP OK' || return 1
    PORT=$2 exec "$W/v/bin/python" "$H/serve.py"
}
shop new 8401 1 >"$W/log/serve-new" 2>&1 & shop old 8402 2 >"$W/log/serve-old" 2>&1 &
for u in 8401/rodeo/2027/ 8402/rodeo/2027/ 23000/api/v1/health; do
    for i in $(seq 240); do curl -sf -o /dev/null "http://127.0.0.1:$u" && continue 2; sleep 1; done; die "no answer from $u"
done
step "testing"
PYTHONUNBUFFERED=1 "$W/v/bin/python" "$H/drive.py"; r=$?
[ $r = 0 ] || { for s in new old btcpay; do echo "== $s"; grep -iE 'error|exception|traceback|fail' "$W/log/$([ $s = btcpay ] && echo btcpay || echo serve-$s)" | sed -E 's/[A-Za-z0-9+\/]{30,}/(long)/g' | cut -c1-200 | sort | uniq -c | sort -rn | head -12; done
    echo "== end of serve-new"; tail -n 45 "$W/log/serve-new" | sed -E 's/[A-Za-z0-9+\/]{30,}/(long)/g' | cut -c1-200; }
exit $r
