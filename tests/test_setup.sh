T=$(mktemp -d); mkdir $T/p; export SEISMO_ALERT=$T/alert.json SEISMO_CONF=$T/c.json SEISMO_FSTAB=$T/f SEISMO_PORTS=$T/p SEISMO_WAIT=2; . "$(dirname "$0")/../seismo-setup.sh"
t(){ [ "$2" = "$3" ] && echo "pass  $1" || { echo "FAIL  $1: $2 / $3"; F=1; }; }
touch $T/u0 $T/u1; ln -s $T/u0 $T/p/usb-0:1.1; ln -s $T/u0 $T/p/usbv2-0:1.1
t "one adapter listed once" "$(adapters)" "$T/p/usb-0:1.1"; b=$(adapters); ln -s $T/u1 $T/p/usb-0:1.2; ln -s $T/u1 $T/p/usbv2-0:1.2
t "finds the new one" "$(one_new "$b")" "$T/p/usb-0:1.2"
write_conf /v 8.7 /h 50 35.1 -106.6 "Town \"R\"" ; t "settings" "$(python3 -c "import json;c=json.load(open('$T/c.json'));print(c['sensors'][0]['port'],c['sensors'][0]['channel'],c['sensors'][1]['channel'],c['place'])")" '/v MHZ SH1 Town "R"'
t "MEL2 is vertical" "$(python3 -c "import json;c=json.load(open('$T/c.json'));print([x['station'] for x in c['sensors']])")" "['MEL2', 'MEL1']"
write_conf /v 8.7 /h 8.7 351 0 x 2>/dev/null; t "bad latitude refused" $? 1
printf 'UUID=root / ext4 defaults 0 1\nUUID=old /srv/seismo ext4 x 0 2\n' > $T/f; fstab_add NEW ext4 defaults; t "fstab" "$(grep -c . $T/f) $(grep -c old $T/f)" "2 0"
set_listen 0.0.0.0; t "screen at home, other settings kept" "$(python3 -c "import json;c=json.load(open('$T/c.json'));print(c['listen'],c['place'],len(c['sensors']))")" '0.0.0.0 Town "R" 2'
write_conf /v 8.7 /h 8.7 35 -106 Town; t "sensor setup keeps that choice" "$(grep -c '"listen": "0.0.0.0"' $T/c.json)" 1
t "Enter takes the default" "$(echo | ask Latitude 35.084 90)" 35.084
t "the saved position is offered" "$(saved latitude 1) $(CONF=/none; saved latitude 1)" "35.0 1"
t "bad answers are asked again" "$(printf 'abc\n351\n-20.5\n' | ask Latitude 35.084 90)" -20.5
write_conf /v 50 /h 50 35 -106 Town; t "code change remembers the old one" "$(python3 -c "import json;c=json.load(open('$T/c.json'))['sensors'][0];print(c['channel'],c['old_channels'])")" "SHZ ['MHZ']"
# a v3 or v4 setup is switched once, an install repeated changes nothing, and flip undoes it
P=$(cd "$(dirname "$0")/.." && pwd)/app; O=$APP; APP=$P; echo '{"data_dir":"'$T'/r","spare_dir":"'$T'/sp","sensors":[{"name":"Vertical","station":"MEL1","channel":"MHZ","port":"/a"},{"name":"Horizontal","station":"MEL2","channel":"MH1","port":"/b"}]}' > $T/c.json; cp $T/c.json $T/first.json
show() { python3 -c "import json;print(*[x['name'][0]+x['station'][3]+x['channel']+x['port'] for x in json.load(open('$T/c.json'))['sensors']])"; }
fix_channels >/dev/null; t "MEL labels switched" "$(show)" "V2MHZ/b H1MH1/a"; fix_channels; t "only once" "$(show)" "V2MHZ/b H1MH1/a"
t "first setup kept" "$(cmp $T/first.json $T/c.json.before-v5 && echo same)" same; fix_channels flip >/dev/null; t "flip undoes it" "$(show)" "V1MHZ/a H2MH1/b"; APP=$O
# the check at the end of an update, against a stand-in program
fake() { python3 - "$1" <<'PY' & FAKE=$!
import http.server,json,sys,time
class H(http.server.BaseHTTPRequestHandler):
    def log_message(s,*a): pass
    def do_GET(s):
        n=time.time(); x=lambda name,k:{"name":name,"station":"MEL"+name[0],"samples":k,"last":n if k else None}
        b=json.dumps({"now":n,"sensors":[x("Vertical",50),x("Horizontal",int(sys.argv[1]))]}).encode(); s.send_response(200); s.send_header("Content-Length",str(len(b))); s.end_headers(); s.wfile.write(b)
http.server.HTTPServer(("127.0.0.1",18377),H).serve_forever()
PY
}
URL=http://127.0.0.1:18377; LISTEN=4
fake 50; o=$(all_sending); t "all sensors sending" "$? $(tail -1 <<<"$o")" "0 Every sensor is recording."; kill $FAKE; wait $FAKE 2>/dev/null
fake 0; o=$(all_sending); t "a silent sensor is flagged" "$? $(grep -c 'NOT RECORDING: Horizontal (MELH)$' <<<"$o")" "1 1"; kill $FAKE; wait $FAKE 2>/dev/null
LISTEN=1; o=$(all_sending); t "a program that does not answer is flagged" "$? $(grep -c 'does not answer' <<<"$o")" "1 1"
dpkg-query() { echo installed; }; apt-get() { echo CALLED; }; t "nothing to install, no waiting" "$(packages a b)" ""
(ipv4 192.168.1.30) 2>/dev/null; t "address accepted" $? 0; (ipv4 "1.2.3.4; reboot") 2>/dev/null; t "bad address refused" $? 1
t "only the website Pi may connect" "$(only_from 192.168.1.30 | grep -c -e '^IPAddressDeny=any$' -e '^IPAddressAllow=localhost 192.168.1.30$')" 2
a=$(alert_topic "$(id -un)"); t "a long secret topic only the recorder can read" "$(grep -cE '^seismo-[0-9a-f]{24}$' <<<"$a") $(stat -c %a $ALERT) $(grep -c "$a" $ALERT)" "1 600 1"
t "running it again keeps the topic" "$(alert_topic "$(id -un)")" "$a"; rm $ALERT; t "a new one after off" "$([ "$(alert_topic "$(id -un)")" != "$a" ] && echo new)" new
exit ${F:-0}
