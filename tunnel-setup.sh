#!/bin/bash
# Website Pi: sets up the seismograph website, then a Cloudflare tunnel to it.
#   sudo bash tunnel-setup.sh RECORDER-ADDRESS WEB-NAME
# Only the view-only website on this Pi (port 8081) goes through the tunnel.
set -u
rec=${1:?recorder address} name=${2:?web name}
here=$(cd "$(dirname "$0")" && pwd)
die() { printf 'STOPPED: %s\n' "$*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "run this with sudo"

bash "$here/seismo-setup.sh" website "$rec" || exit 1

# The program comes from Cloudflare's own package, already downloaded and checked, and is copied
# in directly so this does not wait for Ubuntu's updates. It keeps itself up to date.
if ! command -v cloudflared >/dev/null; then
    install -m 755 "$here/../cf/x/usr/bin/cloudflared" /usr/local/bin/cloudflared || die "cloudflared was not copied"
fi
# Left by the first try, which waited for Ubuntu's updates.
[ -x /usr/bin/cloudflared ] || rm -f /etc/apt/sources.list.d/cloudflared.list /etc/apt/apt.conf.d/52cloudflared
cloudflared --version || die "cloudflared does not run on this Pi"

conf=/etc/cloudflared cert=/root/.cloudflared/cert.pem
mkdir -p "$conf"
if [ ! -f "$conf/seismo.json" ]; then
    for i in 1 2 3 4 5 6; do
        [ -f "$cert" ] && break
        echo; echo ">>> Open the link below, sign in to Cloudflare, pick ${name#*.} and press Authorize."
        cloudflared tunnel login
    done
    [ -f "$cert" ] || die "Cloudflare was not approved; run this again"
    cloudflared tunnel create --credentials-file "$conf/seismo.json" seismo || die "the tunnel was not created"
    chmod 600 "$conf/seismo.json"
fi
id=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["TunnelID"])' "$conf/seismo.json") || die "no tunnel id"
cat > "$conf/config.yml" <<Y
tunnel: $id
credentials-file: $conf/seismo.json
ingress:
  - hostname: $name
    service: http://127.0.0.1:8081
  - service: http_status:404
Y
cloudflared --config "$conf/config.yml" tunnel ingress validate || die "the tunnel settings are wrong"
if [ -f "$cert" ]; then
    # Refuses if the name already points somewhere else.
    cloudflared tunnel route dns "$id" "$name" || die "the web address was not added"
fi
[ -f /etc/systemd/system/cloudflared.service ] || cloudflared --config "$conf/config.yml" service install || die "the tunnel service was not installed"
systemctl enable cloudflared && systemctl restart cloudflared || die "the tunnel did not start"
sleep 8
systemctl is-active --quiet cloudflared || die "the tunnel stopped; see: journalctl -u cloudflared"
# This key can change the domain's DNS and is not needed to run the tunnel.
rm -f "$cert"
echo "DONE: https://$name"
