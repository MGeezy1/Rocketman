#!/bin/bash
# Sets up one Raspberry Pi 4B (Ubuntu 26.04 Server or Desktop) as a two-sensor seismograph.
# It never formats a drive and never deletes recordings.
#
#   sudo bash seismo-setup.sh     install the program, NIST time and startup
#   sudo seismo sensors           find both sensors, test them, start recording
#   sudo seismo flip              swap which sensor is called vertical and horizontal
#   sudo seismo drive             optional: record to an already formatted USB drive
#   seismo check                  show whether everything is healthy
#   seismo show                   open the screen, or show its address
#   sudo seismo screen home       let your home network and Tailscale devices open the screen
#   sudo seismo screen private    let only this Pi open it
#   sudo seismo publish           start the view-only website on this Pi
#   sudo seismo publish ADDRESS   or supply its data to the website Pi at ADDRESS
#   sudo seismo unpublish         stop either one
#   sudo seismo alert             send alerts through the ntfy app, while no phone is connected on the Website tab
#   sudo seismo alert test        send a test alert
#   sudo seismo alert off         stop the alerts and delete the secret topic name
#
# On the website Pi only, with the recorder Pi's address:
#   sudo bash seismo-setup.sh website ADDRESS
set -u

APP=/opt/seismograph
CONF=${SEISMO_CONF:-/etc/seismo.json}
ALERT=${SEISMO_ALERT:-/etc/seismo-alert.json}
FSTAB=${SEISMO_FSTAB:-/etc/fstab}
PORTS=${SEISMO_PORTS:-/dev/serial/by-path}
MNT=/srv/seismo
URL=${SEISMO_URL:-http://localhost:8080}
WAIT=${SEISMO_WAIT:-30}
LISTEN=${SEISMO_LISTEN:-75}                 # long enough for the program to reopen a silent port

say()  { printf '%s\n' "$*"; }
die()  { printf 'STOPPED: %s\n' "$*" >&2; exit 1; }
root() { [ "$(id -u)" = 0 ] || die "run this with sudo"; }

# Installs only what is missing, so an update does not wait for Ubuntu's own updates.
packages() {
    local p need=() i
    for p in "$@"; do
        [ "$(dpkg-query -W -f '${db:Status-Status}' "$p" 2>/dev/null)" = installed ] || need+=("$p")
    done
    [ ${#need[@]} = 0 ] && return
    say "Installing ${need[*]}. If Ubuntu is still updating itself, this waits for up to 15 minutes."
    for ((i = 0; i < 90; i++)); do
        apt-get update && break
        [ "$i" = 5 ] && say "Still waiting for Ubuntu's updates or the internet connection..."
        sleep 10
    done
    apt-get -o DPkg::Lock::Timeout=900 install -y "${need[@]}" || die "package install failed; check the internet connection"
}

cmd_install() {
    root
    local user=${SUDO_USER:-} home src
    src=$(cd "$(dirname "$0")" && pwd)
    [ -n "$user" ] && [ "$user" != root ] || die "run with sudo from your normal account"
    [ -f "$src/app/seismograph.py" ] || die "the app folder must be next to this script"
    home=$(getent passwd "$user" | cut -d: -f6)

    packages python3-numpy python3-serial python3-cryptography chrony exfatprogs avahi-daemon

    # No 'iburst': it polls every 2 s and NIST asks for at least 4 s.
    # Ubuntu's own time servers stay as backup and set the clock at startup.
    echo 'server time.nist.gov minpoll 6 maxpoll 10 prefer' > /etc/chrony/sources.d/nist.sources
    systemctl enable --now chrony && systemctl restart chrony || die "chrony did not start"

    # Stop ModemManager from probing the sensors as if they were modems.
    echo 'SUBSYSTEM=="tty", KERNEL=="ttyUSB*|ttyACM*", ENV{ID_MM_DEVICE_IGNORE}="1"' \
        > /etc/udev/rules.d/70-seismo.rules
    udevadm control --reload

    mkdir -p "$APP" "$MNT"
    cp -R "$src/app/." "$APP/" && install -m 755 "$0" /usr/local/bin/seismo || die "could not copy the program"
    cat > /etc/systemd/system/seismograph.service <<UNIT
[Unit]
Description=Seismograph recorder
After=network.target local-fs.target
ConditionPathExists=/etc/seismo.json

[Service]
User=$user
SupplementaryGroups=dialout
StateDirectory=seismograph seismograph-keys
ExecStart=/usr/bin/python3 $APP/seismograph.py /etc/seismo.json
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
    # The public page gets its own throwaway user, which can read recordings and nothing more.
    cat > /etc/systemd/system/seismograph-public.service <<UNIT
[Unit]
Description=Seismograph public page (view only)
After=seismograph.service
ConditionPathExists=/etc/seismo.json

[Service]
DynamicUser=yes
ExecStart=/usr/bin/python3 $APP/public.py /etc/seismo.json
Environment=PYTHONDONTWRITEBYTECODE=1
Restart=always
RestartSec=5
Nice=10
CPUQuota=100%
MemoryMax=600M
ProtectSystem=strict
ProtectHome=yes
PrivateDevices=yes
NoNewPrivileges=yes
CapabilityBoundingSet=
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX

[Install]
WantedBy=multi-user.target
UNIT
    systemctl daemon-reload && systemctl enable seismograph.service || die "could not set up startup"
    if [ -f "$CONF" ]; then
        systemctl stop seismograph.service
        fix_channels || say "The channel names were left as they are."
        systemctl restart seismograph.service
    fi
    systemctl try-restart seismograph-public.service

    if has_desktop; then
        install -d -o "$user" -g "$user" "$home/.config" "$home/.config/autostart"
        cat > "$home/.config/autostart/seismograph.desktop" <<'DESK'
[Desktop Entry]
Type=Application
Name=Seismograph
Exec=/usr/local/bin/seismo show
DESK
        chown "$user": "$home/.config/autostart/seismograph.desktop"
    fi
    if [ -f "$CONF" ]; then
        say "Updated to version $(sed -n 's/^VERSION = //p' "$APP/seismograph.py"). Your sensor settings and recordings are unchanged."
        all_sending
        return
    fi
    say "Installed version $(sed -n 's/^VERSION = //p' "$APP/seismograph.py"). Next: sudo seismo sensors"
    say "A USB drive is optional. Until you add one with 'sudo seismo drive', recordings go to the SD card."
}

# After a restart: waits until every sensor sends readings, and says so plainly if one does not.
all_sending() {
    say "Checking that every sensor sends readings. This takes up to $LISTEN seconds."
    python3 - "$URL" "$LISTEN" <<'PY'
import json, sys, time, urllib.request
end, quiet = time.time() + float(sys.argv[2]), None
while True:
    try:
        s = json.load(urllib.request.urlopen(sys.argv[1] + "/api/status", timeout=5))
        quiet = [f"{x['name']} ({x['station']})" for x in s["sensors"] if x["samples"] < 10 or s["now"] - x["last"] > 5]
    except (OSError, ValueError):
        pass
    if quiet == []:
        print("Every sensor is recording.")
        sys.exit(0)
    if time.time() > end:
        break
    time.sleep(1)
print("\n" + "*" * 72)
if quiet is None:
    print("  NOT RECORDING: the program does not answer.\n  To see why: systemctl status seismograph")
else:
    print(f"  NOT RECORDING: {' and '.join(quiet)}\n  Unplug its USB cable, wait a few seconds and plug it into the same socket.\n  Then run: seismo check")
print("*" * 72)
sys.exit(1)
PY
}

has_desktop() { compgen -G "/usr/share/*sessions/*.desktop" >/dev/null; }

cmd_drive() {
    root
    local user=${SUDO_USER:-root} part dev type uuid rootdisk disk opts
    lsblk -o NAME,SIZE,FSTYPE,LABEL,MODEL,MOUNTPOINTS
    read -rp "Partition to record to, for example sda1: " part
    dev=/dev/${part#/dev/}
    [ -b "$dev" ] || die "$dev is not there"
    disk=$(lsblk -no PKNAME "$dev" | head -1)
    rootdisk=$(lsblk -no PKNAME "$(findmnt -no SOURCE /)" | head -1)
    [ -n "$disk" ] || die "$dev is a whole disk; choose a partition such as ${part}1"
    [ "$disk" != "$rootdisk" ] || die "$dev is on the card Ubuntu runs from"
    type=$(blkid -o value -s TYPE "$dev"); uuid=$(blkid -o value -s UUID "$dev")
    [ -n "$uuid" ] || die "$dev has no readable format. This script will not format it; see the guide"
    case $type in
        ext4)  opts=defaults ;;
        exfat) opts=uid=$(id -u "$user"),gid=$(id -g "$user") ;;
        *)     die "$dev is '$type'; this needs ext4 or exfat. This script will not format it; see the guide" ;;
    esac
    fstab_add "$uuid" "$type" "$opts"
    systemctl daemon-reload
    findmnt -n "$dev" >/dev/null && umount "$dev"
    mount "$MNT" || die "could not mount $dev"
    mkdir -p "$MNT/recordings" "$MNT/saved"
    [ "$type" = ext4 ] && chown "$user": "$MNT/recordings" "$MNT/saved"
    [ -f "$CONF" ] && systemctl restart seismograph.service
    say "Recordings will go to $MNT/recordings and saved events to $MNT/saved"
    [ -f "$CONF" ] || say "Next: sudo seismo sensors"
}

# nofail: the Pi still starts if the drive is unplugged.
fstab_add() {
    cp -p "$FSTAB" "$FSTAB.before-seismo.$(date +%s)" || die "could not back up $FSTAB"
    sed -i "\|[[:space:]]${MNT}[[:space:]]|d" "$FSTAB"
    printf 'UUID=%s %s %s %s,nofail,x-systemd.device-timeout=20 0 2\n' "$1" "$MNT" "$2" "$3" >> "$FSTAB"
}

# One line per USB serial adapter: the name that depends on its USB socket.
adapters() {
    local l seen=' ' t
    for l in "$PORTS"/*; do
        [ -e "$l" ] || continue
        t=$(readlink -f "$l")
        [[ $seen == *" $t "* ]] && continue          # Ubuntu can list one adapter twice
        seen+="$t "; echo "$l"
    done
}
one_new() {
    local i new
    for ((i = 0; i < WAIT; i++)); do
        new=$(comm -13 <(sort <<<"$1") <(adapters | sort))
        [ -n "$new" ] && [ "$(wc -l <<<"$new")" = 1 ] && { echo "$new"; return 0; }
        sleep 1
    done
    return 1
}
listen() {   # name port
    local out raw
    raw=/var/lib/seismograph/raw-$1.txt
    mkdir -p /var/lib/seismograph
    say "  Listening to the $1 sensor for 15 seconds..." >&2
    sleep 2
    out=$(python3 "$APP/probe.py" "$2" 15 "$raw") || die "could not open the $1 sensor"
    say "  $out" >&2
    [[ $out == *'"ok": true'* ]] || die "the $1 sensor's data is not in the expected form. Send me $raw"
    sed 's/.*"rate": \([0-9.]*\).*/\1/' <<<"$out"
}
# Asks until the answer is a number in range. Enter alone takes the value in brackets.
ask() {   # name default limit
    local x
    while read -rp "$1 [$2]: " x; do
        x=${x:-$2}
        python3 -c 'import sys; sys.exit(not abs(float(sys.argv[1])) <= float(sys.argv[2]))' "$x" "$3" 2>/dev/null && { echo "$x"; return; }
        say "  Type a number such as $2, or press Enter to use it." >&2
    done
}
fix_channels() {
    PYTHONDONTWRITEBYTECODE=1 python3 - "$APP" "$CONF" "${1:-}" <<'PY'
import json, os, shutil, sys
sys.path.insert(0, sys.argv[1])
from recorder import fix_channels, flip_sensors
with open(sys.argv[2]) as f:
    cfg = json.load(f)
fixed, flipped = fix_channels(cfg), False
# Until version 5, MEL1 was set up as the vertical sensor. It is the horizontal one. Switched once.
if sys.argv[3] == "flip" or not cfg.get("mels_switched"):
    flipped = flip_sensors(cfg)
    cfg["mels_switched"] = True
if fixed or flipped:
    if not os.path.exists(sys.argv[2] + ".before-v5"):
        shutil.copy2(sys.argv[2], sys.argv[2] + ".before-v5")
    with open(sys.argv[2] + ".new", "w") as f:
        json.dump(cfg, f, indent=1)
    os.chmod(sys.argv[2] + ".new", 0o644)
    os.replace(sys.argv[2] + ".new", sys.argv[2])
    print("Sensors: " + " and ".join(f"{c['name']} is {c['station']} ({c['channel']})" for c in cfg["sensors"]) + ". Earlier recordings stay readable.")
PY
}
saved() { python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$CONF" "$1" 2>/dev/null || echo "$2"; }
cmd_sensors() {
    root
    local before h v hr vr lat lon place
    systemctl stop seismograph.service 2>/dev/null
    read -rp "Unplug BOTH sensors from USB, then press Enter. "; sleep 2
    before=$(adapters)
    read -rp "Plug in the HORIZONTAL sensor, then press Enter. "
    h=$(one_new "$before") || die "no new adapter appeared for the horizontal"
    hr=$(listen horizontal "$h") || exit 1
    before=$(adapters)
    read -rp "Plug in the VERTICAL sensor, then press Enter. "
    v=$(one_new "$before") || die "no new adapter appeared for the vertical"
    vr=$(listen vertical "$v") || exit 1
    # Enter keeps the position from an earlier setup. The first time it is the centre of Albuquerque.
    lat=$(ask Latitude "$(saved latitude 35.084)" 90); lon=$(ask Longitude "$(saved longitude -106.651)" 180)
    read -rp "Place name to show: " place
    write_conf "$v" "$vr" "$h" "$hr" "$lat" "$lon" "$place" || die "settings were not saved"
    systemctl restart seismograph.service || die "the recorder did not start"
    all_sending || return 1
    say "Keep each sensor in its own USB socket. To see it, run: seismo show"
}
write_conf() {
    python3 - "$CONF" "$@" <<'PY'
import json, os, sys
path, v, vr, h, hr, lat, lon, place = sys.argv[1:]
lat, lon = float(lat), float(lon)
if not (-90 <= lat <= 90 and -180 <= lon <= 180):
    sys.exit("latitude or longitude is out of range")
band = lambda r: "M" if float(r) < 10 else "S"
old = {}
if os.path.exists(path):
    with open(path) as f:
        old = json.load(f)
was = {c["station"]: c for c in old.get("sensors", [])}
def sensor(name, station, code, port):       # keep earlier recordings readable if the code changes
    o = was.get(station, {})
    codes = [x for x in dict.fromkeys([o.get("channel"), *o.get("old_channels", [])]) if x and x != code]
    return {"name": name, "station": station, "channel": code, "port": port, "baud": 9600, **({"old_channels": codes} if codes else {})}
new = {"mels_switched": True, **{"listen": "127.0.0.1", "web_port": 8080, "days_to_keep": 0}, **old,
       "place": place, "latitude": lat, "longitude": lon, "mount": "/srv/seismo",
       "data_dir": "/srv/seismo/recordings", "spare_dir": "/var/lib/seismograph",
       "sensors": [sensor("Vertical", "MEL2", band(vr) + "HZ", v),
                   sensor("Horizontal", "MEL1", band(hr) + "H1", h)]}
with open(path, "w") as f:
    json.dump(new, f, indent=1)
os.chmod(path, 0o644)
PY
}

cmd_flip() {
    root
    [ -f "$CONF" ] || die "run 'sudo seismo sensors' first"
    systemctl stop seismograph.service
    fix_channels flip; local r=$?
    systemctl restart seismograph.service; systemctl try-restart seismograph-public.service
    all_sending && return $r
}
cmd_show() {
    local i
    for ((i = 0; i < 60; i++)); do
        curl -sf "$URL/api/status" >/dev/null && break
        sleep 1
    done
    [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] && exec xdg-open "$URL"
    if grep -q '"listen": "0.0.0.0"' "$CONF"; then
        say "On any computer at home, open http://$(hostname).local:8080 or http://$(hostname -I | cut -d' ' -f1):8080"
        local ts
        ts=$(tailscale ip -4 2>/dev/null) && [ -n "$ts" ] && say "On your Tailscale devices, open http://$ts:8080" || true
    else
        say "The screen opens only on this Pi. To open it from other computers at home: sudo seismo screen home"
    fi
}

cmd_screen() {
    root
    local at
    [ -f "$CONF" ] || die "set up the sensors first: sudo seismo sensors"
    case ${1:-} in
        home)    at=0.0.0.0 ;;
        private) at=127.0.0.1 ;;
        *)       die "choose one: seismo screen home, or seismo screen private" ;;
    esac
    set_listen "$at" || die "settings were not saved"
    systemctl restart seismograph.service || die "the recorder did not start"
    [ "$1" = private ] || say "Anyone on your home network or Tailscale can now see the screen and save events. There is no password."
    cmd_show
}
set_listen() {
    python3 -c 'import json, os, sys
c = json.load(open(sys.argv[1]))
c["listen"] = sys.argv[2]
with open(sys.argv[1] + ".new", "w") as f:
    json.dump(c, f, indent=1)
os.chmod(sys.argv[1] + ".new", 0o644)
os.replace(sys.argv[1] + ".new", sys.argv[1])' "$CONF" "$1"
}

ipv4() {
    python3 -c 'import ipaddress, sys; ipaddress.IPv4Address(sys.argv[1])' "$1" 2>/dev/null \
        || die "'$1' is not an address like 192.168.1.30"
}
cmd_publish() {
    root
    local site=${1:-} extra=/etc/systemd/system/seismograph-public.service.d
    [ -f "$CONF" ] || die "set up the sensors first: sudo seismo sensors"
    [ -z "$site" ] || ipv4 "$site"
    rm -rf "$extra"
    if [ -n "$site" ]; then
        mkdir -p "$extra"
        only_from "$site" > "$extra/website.conf"
    fi
    systemctl daemon-reload
    systemctl enable seismograph-public.service && systemctl restart seismograph-public.service \
        || die "the public page did not start"
    if [ -n "$site" ]; then
        say "Only the website Pi at $site can fetch the view-only data. This Pi's address: $(hostname -I)"
        say "Next, on the website Pi: sudo bash seismo-setup.sh website THIS-PI'S-ADDRESS"
    else
        say "The view-only website is running on this Pi at http://localhost:8081"
        say "Look at it first. It reaches the internet only after you connect a Cloudflare tunnel to it."
    fi
}
only_from() {
    printf '[Service]\nEnvironment=SEISMO_LISTEN=0.0.0.0\nIPAddressDeny=any\nIPAddressAllow=localhost %s\n' "$1"
}
cmd_unpublish() {
    root
    systemctl disable --now seismograph-public.service && say "The public page is off. Recording continues."
}

# The alerts go through the free ntfy app. Whoever knows the topic's name can read them, so it is a long random one, made
# here and kept in a file that only root and the recorder can read.
cmd_alert() {
    root
    local user topic
    case ${1:-} in
        off)  rm -f "$ALERT" && say "Phone alerts are off, and the secret topic name is deleted from this Pi."; return ;;
        test) python3 "$APP/alert.py" "$ALERT"; return ;;
        '')   ;;
        *)    die "choose one: seismo alert, seismo alert test, or seismo alert off" ;;
    esac
    user=$(systemctl show -p User --value seismograph.service)
    [ -n "$user" ] || die "install the program first: sudo bash seismo-setup.sh"
    topic=$(alert_topic "$user") || die "settings were not saved"
    say "1. On the phone that should get the alerts, install the free app called ntfy."
    say "2. Copy this topic name and send it to that phone in a private message. In the app, tap + and paste it:"
    say ""
    say "      $topic"
    say ""
    say "   It works like a password: give it only to who should get the alerts."
    read -rp "3. When the app shows the topic, press Enter here to send a test alert. " _
    python3 "$APP/alert.py" "$ALERT" || die "try it again later with: sudo seismo alert test"
    say "The phone should show it soon. From now on, one alert comes for each newly detected quake."
}
alert_topic() {   # user; shows the topic, and makes one the first time
    python3 -c 'import json, os, secrets, shutil, sys
path, user = sys.argv[1:]
try:
    with open(path) as f:
        topic = json.load(f)["topic"]
except (FileNotFoundError, ValueError, KeyError):
    topic = "seismo-" + secrets.token_hex(12)
    new = path + ".new"
    if os.path.exists(new):
        os.remove(new)
    with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump({"service": "ntfy", "topic": topic}, f)
    shutil.chown(new, user)
    os.replace(new, path)
print(topic)' "$ALERT" "$1"
}

# The website Pi: only the pages and a relay, no recorder.
cmd_website() {
    root
    local src rec=${1:-}
    src=$(cd "$(dirname "$0")" && pwd)
    [ -f "$src/app/website.py" ] || die "the app folder must be next to this script"
    [ -n "$rec" ] || die "add the recorder Pi's address, for example: website 192.168.1.20"
    packages python3
    ipv4 "$rec"
    mkdir -p "$APP" && cp -R "$src/app/website.py" "$src/app/space.py" "$src/app/web" "$APP/" || die "could not copy the program"
    website_unit "$rec" > /etc/systemd/system/seismograph-website.service
    systemctl daemon-reload && systemctl enable seismograph-website.service \
        && systemctl restart seismograph-website.service || die "the website did not start"
    sleep 2
    python3 -c 'import urllib.request; urllib.request.urlopen("http://127.0.0.1:8081/api/status", timeout=15)' 2>/dev/null \
        || die "the website is running but gets no data from $rec. On that Pi run: sudo seismo publish $(hostname -I | cut -d' ' -f1)"
    say "The website is running on this Pi at http://localhost:8081 with data from $rec"
    say "It reaches the internet only after you connect a Cloudflare tunnel to it."
}
website_unit() {
    cat <<UNIT
[Unit]
Description=Seismograph website
After=network.target

[Service]
DynamicUser=yes
ExecStart=/usr/bin/python3 $APP/website.py $1
Environment=PYTHONDONTWRITEBYTECODE=1
Restart=always
RestartSec=5
MemoryMax=300M
ProtectSystem=strict
ProtectHome=yes
PrivateDevices=yes
NoNewPrivileges=yes
CapabilityBoundingSet=
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX

[Install]
WantedBy=multi-user.target
UNIT
}

cmd_check() {
    python3 - "$URL" <<'PY'
import json, shutil, sys, time, urllib.request
bad = []
def line(ok, text):
    print(("  OK    " if ok else "  FIX   ") + text)
    ok or bad.append(text)
try:
    s = json.load(urllib.request.urlopen(sys.argv[1] + "/api/status", timeout=5))
except OSError:
    line(False, "the recorder is not running; see: systemctl status seismograph")
    sys.exit(1)
for x in s["sensors"]:
    if x["last"] and s["now"] - x["last"] < 10 and not x["error"]:
        line(True, f"{x['name']} ({x['station']}): {x['state']}, " + (f"{x['rate']} samples a second" if x["rate"] else "measuring its rate"))
    else:
        since = time.strftime("%b %d, %H:%M:%S", time.localtime(x["last"])) if x["last"] else "the program started"
        line(False, f"{x['name']} ({x['station']}): {x['state']}, last reading: {since if x['last'] else 'none since ' + since}. {x['error']}")
    if x["samples"] and x["bad_lines"] > 0.01 * x["samples"]:
        line(False, f"{x['name']}: {x['bad_lines']} unreadable lines; check its cable")
line(s["drive"] or not s["drive_expected"], "USB drive connected" if s["drive"] else "USB drive missing; recording to the SD card"
     if s["drive_expected"] else "recording to the SD card; no USB drive set up yet")
line(s["free"] > 2e9, f"{s['free'] / 1e9:.0f} GB free for recordings")
d = shutil.disk_usage("/")
line(d.free > 0.1 * d.total, f"SD card {100 * d.used // d.total}% full")
line(bool(s["clock"]), "clock " + ("synchronized" if s["clock"] else "not synchronized"))
m = {l.split(":")[0]: int(l.split()[1]) for l in open("/proc/meminfo")}
line(m["MemAvailable"] > 0.1 * m["MemTotal"], f"{100 * m['MemAvailable'] // m['MemTotal']}% of memory available")
w = s["world"]
line(bool(w["updated"] and s["now"] - w["updated"] < 3600), "world event list " + (w["error"] or "up to date"))
a = s.get("alert") or {}
if a.get("on") or a.get("error"):
    line(not a["error"], "phone alerts " + (a["error"] or "on"))
if a.get("lost"):
    line(False, "the phone does not accept alerts any more; connect it again on the Website tab")
sys.exit(1 if bad else 0)
PY
    local r=$?
    chronyc -N sources 2>/dev/null | grep 'time.nist.gov' || say "  FIX   NIST time server missing"
    return $r
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
    case ${1:-} in
        '') if [ "$(basename "$0")" = seismo ]; then sed -n '2,21p' "$0" | sed 's/^# \{0,1\}//'; else cmd_install; fi ;;
        drive|sensors|flip|check|show|screen|publish|unpublish|website|alert) "cmd_$1" "${2:-}" ;;
        *) sed -n '2,21p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
    esac
fi
