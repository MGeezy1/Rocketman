#!/usr/bin/env python3
"""Seismograph: records two home-built seismometers and shows them in a browser.

    python3 seismograph.py /etc/seismo.json       record and show the screen
"""
import ipaddress, json, os, re, signal, socket, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
import numpy as np
from recorder import DATA, PER, Sensor, Store, load_config, pack, unpack
from signals import bandpass, envelope, settled, unring, pieces, spectrogram, peak
from website import packed
from local import Local
from push import Denied
from world import World

VERSION = 21
HERE = os.path.dirname(os.path.abspath(__file__))
FILES = {"/": ("index.html", "text/html; charset=utf-8"), "/land.json": ("land.json", "application/json"),
         "/map.json": ("map.json", "application/json"), "/faults.json": ("faults.json", "application/json"),
         "/icon.png": ("icon.png", "image/png")}
EVENT_ID = re.compile(r"\d{4}-\d\d-\d\d_\d{6}(_\d+)?")
SITE = {"title": "Seismograph", "welcome": "", "about": ""}
FILTERS = {"none": (None, None), "far": (0.03, 0.1), "near": (0.5, 3.0), "calm": (None, None)}
STILL = ("near", "calm")                                     # these also take the ringing of a sensor out


def clock_ok():
    """True when the system clock is synchronized (NIST through chrony)."""
    try:
        import ctypes
        buf = ctypes.create_string_buffer(256)
        return ctypes.CDLL(None).adjtimex(buf) not in (5, -1)
    except (OSError, AttributeError):
        return None


class App:
    def __init__(self, cfg, start=True):
        self.cfg, self.store = cfg, Store(cfg)
        self.sensors = [Sensor(c, self.store) for c in cfg["sensors"]]
        self.world = World(cfg, self.sensors)
        self.local = Local(self.sensors, self.world.station)
        if start:
            for s in self.sensors:
                s.start()
            self.world.start()
            threading.Thread(target=self.daily, daemon=True).start()

    def daily(self):
        while True:
            self.store.prune()
            time.sleep(86400)

    def status(self):
        return {"now": time.time(), "version": VERSION, "demo": self.cfg.get("demo", False), "clock": clock_ok(),
                "place": self.cfg.get("place", ""), "lat": self.cfg["latitude"], "lon": self.cfg["longitude"],
                "drive": self.store.drive_ok(), "drive_expected": self.store.drive_expected(), "free": self.store.free(),
                "sensors": [s.status() for s in self.sensors],
                "world": {"updated": self.world.updated, "error": self.world.error, "nuclear": self.world.nuclear}, "alert": self.world.alerts.status()}

    def traces(self, a, b, bins, flt, spec, fine=False, abq=False):
        """abq: with the Albuquerque station as one more. fine: for the private screen. Sends every sample when the view is short enough to show them all."""
        lo, hi = FILTERS.get(flt, FILTERS["none"])
        out = []
        for s in [*self.sensors, *([self.world.station] if abq else [])]:
            other = s is self.world.station
            ring = s.ring(b) if flt in STILL and not other else None
            pad = 120 if lo or ring else 0
            coming = other and s.ask(a - pad, min(b + pad, time.time()))
            t, v = s.window(a - pad, b + pad)       # filters need data on both sides
            r = {"name": s.cfg["name"], "station": s.cfg["station"], "lo": [], "hi": [], "spec": None}
            if other:
                r.update(coming=coming, failed=bool(s.error))
            if len(t) > 1:
                if ring:
                    v = unring(t, settled(t, v), ring)
                raw, r["mid"], r["upto"] = v, float(np.median(v)), float(min(t[-1], b))
                v = bandpass(t, v, lo, min(hi, 0.45 / np.median(np.diff(t)))) if lo else v - np.median(v)
                k = (t >= a) & (t <= b)
                if fine and k.sum() <= 3 * bins:
                    r["t"], r["v"] = np.round(t[k] - a, 3).tolist(), np.round(v[k], 1).tolist()
                else:
                    r["lo"], r["hi"] = envelope(t[k], v[k], a, b, bins)
                if k.any():
                    r["peak"], r["steady"] = peak(t[k], v[k], a)
                if spec:
                    r["spec"] = spectrogram(t[k], raw[k], a, b, fine=fine)
            out.append(r)
        return {"start": a, "end": b, "traces": out}

    def capture(self, info, bins=1000):
        """The traces of a saved event, read from its own files."""
        a, b, out = info["start"], info["end"], []
        for s in self.sensors:
            r = {"name": s.cfg["name"], "station": s.cfg["station"], "lo": [], "hi": [], "spec": None}
            try:
                d = np.zeros(0, DATA)
                for code in (s.cfg["channel"], *s.cfg.get("old_channels", [])):
                    path = os.path.join(self.folder(info["id"]), f"{s.cfg['station']}.{code}.mseed")
                    if os.path.exists(path):
                        d = np.fromfile(path, DATA)
                        break
            except OSError:
                d = np.zeros(0, DATA)
            t0, rate, n = unpack(d)
            i = np.arange(PER)
            ok = i < n[:, None]
            t, v = (t0[:, None] + i / np.maximum(rate, 1e-6)[:, None])[ok], d["d"][ok].astype("f8")
            if len(t) > 1:
                q = info.get("quake") or {}
                band = FILTERS["none" if not q else "far" if q["km"] > 1500 else "near"]
                w = bandpass(t, v, band[0], min(band[1], 0.45 / np.median(np.diff(t)))) if band[0] else v - np.median(v)
                r["lo"], r["hi"] = envelope(t, w, a, b, bins)
                r["spec"] = spectrogram(t, v, a, b)
            out.append(r)
        return {"start": a, "end": b, "traces": out}

    # saved events: a folder each, with standard miniSEED files and a small note
    def root(self):
        base = self.store.main if self.store.drive_ok() else self.store.spare
        return os.path.join(os.path.dirname(base.rstrip("/")), "saved") if base == self.store.main \
            else os.path.join(base, "saved")

    def save(self, a, b, title, quake=None):
        if not (0 < b - a <= 6 * 3600):
            raise ValueError("Choose up to 6 hours to save.")
        folder = time.strftime("%Y-%m-%d_%H%M%S", time.gmtime(a))
        path, n = os.path.join(self.root(), folder), 1
        while os.path.exists(path):
            n += 1
            path = os.path.join(self.root(), f"{folder}_{n}")
        got = {}
        for s in self.sensors:
            t, v = s.window(a, b)
            if len(t) < 2:
                continue
            blob, seq = b"", 0
            for i, j in pieces(t):
                rate = s.clock.rate or round(1 / float(np.median(np.diff(t))), 3)
                for m in range(i, j, PER):
                    blob += pack(s.cfg, seq, t[m], rate, v[m:min(j, m + PER)].astype(int))
                    seq += 1
            got[f"{s.cfg['station']}.{s.cfg['channel']}.mseed"] = blob
        if not got:
            raise ValueError("There is no recorded data in that time.")
        os.makedirs(path)
        for name, blob in got.items():
            with open(os.path.join(path, name), "wb") as f:
                f.write(blob)
        q = self.world.find(quake) if quake else None
        info = {"id": os.path.basename(path), "title": (title or "Saved event")[:120], "start": a, "end": b,
                "saved": time.time(), "files": sorted(got), "quake": q and
                {k: q[k] for k in ("id", "mag", "place", "time", "km", "type", "nuclear", "lat", "lon", "depth")},
                "notes": "", "public": False}
        self.write(os.path.join(path, "event.json"), info)
        return info

    @staticmethod
    def write(path, data):
        with open(path + ".new", "w") as f:
            json.dump(data, f, indent=1)
        os.replace(path + ".new", path)

    def roots(self):
        return dict.fromkeys((self.root(), os.path.join(self.store.spare, "saved")))

    def folder(self, event):
        """The folder of a saved event. Only names this program makes are accepted."""
        if EVENT_ID.fullmatch(event):
            for root in self.roots():
                if os.path.isfile(os.path.join(root, event, "event.json")):
                    return os.path.join(root, event)
        raise ValueError("That saved event was not found.")

    def describe(self, event, title, notes, public):
        path = os.path.join(self.folder(event), "event.json")
        with open(path) as f:
            info = json.load(f)
        info.update(title=title.strip()[:120] or "Saved event", notes=notes.strip()[:8000], public=public is True)
        self.write(path, info)
        return info

    def delete(self, event):
        """Deletes a saved event: the files this program made for it. The continuous recording stays."""
        path = self.folder(event)
        with open(os.path.join(path, "event.json")) as f:
            info = json.load(f)
        for name in (*info["files"], "event.json"):
            p = os.path.join(path, os.path.basename(name))
            if os.path.exists(p):
                os.remove(p)
        if not os.listdir(path):
            os.rmdir(path)
        return {"title": info["title"]}

    def erase(self, a, b):
        """Deletes a stretch of the continuous recording of all sensors. Saved events stay."""
        if not 0 < b - a <= 86400:
            raise ValueError("Choose up to 24 hours to delete.")
        if any(s.starting(b) for s in self.sensors):
            raise ValueError("A sensor has only just started. Try again in half a minute.")
        gone = sum([s.erase(a, b) for s in self.sensors])
        if not gone:
            raise ValueError("There is no recording in that time.")
        return {"samples": gone}

    def site(self, new=None):
        """The words on the website: title, welcome text and about text."""
        path = os.path.join(self.store.spare, "site.json")
        try:
            with open(path) as f:
                old = json.load(f)
        except (OSError, ValueError):
            old = {}
        text = {k: str((new or old).get(k) or v).strip()[:8000] for k, v in SITE.items()}
        if new is not None:
            os.makedirs(self.store.spare, exist_ok=True)
            self.write(path, text)
        return text

    def saved(self):
        out = []
        for root in self.roots():
            if os.path.isdir(root):
                for d in os.listdir(root):
                    try:
                        with open(os.path.join(root, d, "event.json")) as f:
                            out.append(json.load(f))
                    except (OSError, ValueError):
                        pass
        return sorted(out, key=lambda e: -e["start"])


TAILNET = ipaddress.ip_network("100.64.0.0/10")            # the addresses Tailscale gives out


def clock(t):
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(float(t)))


def allowed(host, client, here):
    """The private screen answers this Pi, the home network and the owner's Tailscale devices, and
    only under its own name or address. So it stays private even if a router port, a web tunnel
    or Tailscale Funnel is pointed at it. 'here' is the Pi's address that the visitor reached."""
    name = urlparse("//" + (host or "")).hostname or ""
    me = socket.gethostname().split(".")[0].lower()
    client = ipaddress.ip_address(client)
    # Some internet providers use Tailscale's range too, so both ends must be on Tailscale.
    tailscale = client in TAILNET and ipaddress.ip_address(here) in TAILNET
    if not client.is_private and not tailscale:
        return False
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        if tailscale and name.startswith(me + ".") and name.endswith(".ts.net"):
            return True
        return name in {"localhost", *(me + end for end in ("", ".local", ".lan", ".home", ".home.arpa", ".localdomain"))}


def handler(app):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, code, body, kind="application/json", zipped=False):
            body = body if isinstance(body, bytes) else json.dumps(body, separators=(",", ":")).encode()
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if zipped:
                self.send_header("Content-Encoding", "gzip")
            self.end_headers()
            self.wfile.write(body)

        def ours(self):
            return allowed(self.headers.get("Host"), self.client_address[0], self.connection.getsockname()[0])

        def do_GET(self):
            if not self.ours():
                return self.send(403, {"error": "This screen is only for the home network and Tailscale."})
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            try:
                if u.path in FILES:
                    body, zipped = packed(FILES[u.path][0])
                    return self.send(200, body, FILES[u.path][1], zipped)
                if u.path == "/api/status":
                    return self.send(200, app.status())
                if u.path == "/api/live":
                    now = time.time()
                    a = max(float(q["after"]), now - 200)
                    return self.send(200, {"now": now, "sensors": [
                        [[round(t, 3), v] for t, v in s.live(a)] for s in app.sensors]})
                if u.path == "/api/traces":
                    a, b = float(q["start"]), float(q["end"])
                    if not 1 <= b - a <= 8 * 86400:
                        raise ValueError("bad time range")
                    return self.send(200, app.traces(a, b, min(4000, max(50, int(q.get("bins", 1000)))),
                                                     q.get("filter", "none"), q.get("spec") == "1", q.get("fine") == "1", q.get("abq") == "1"))
                if u.path == "/api/local":                   # for the home screen only: it shows when somebody is at home
                    a, b = float(q["start"]), float(q["end"])
                    if not 1 <= b - a <= 90000:
                        raise ValueError("bad time range")
                    return self.send(200, app.local.between(a, b))
                if u.path == "/api/quakes":
                    return self.send(200, app.world.list())
                if u.path == "/api/map":
                    return self.send(200, app.world.map())
                if u.path == "/api/saved":
                    return self.send(200, app.saved())
                if u.path == "/api/site":
                    return self.send(200, app.site())
                self.send(404, {"error": "not found"})
            except (KeyError, ValueError) as e:
                self.send(400, {"error": str(e)})
            except BrokenPipeError:
                pass

        def note(self, *what):
            """One line in the service log for each save and delete. Read it with: journalctl -u seismograph"""
            print(*(ascii(str(w))[1:-1] for w in what), "| asked by", self.client_address[0], flush=True)

        def do_POST(self):
            # Only our own page may save: other web sites open in the browser may not.
            origin = self.headers.get("Origin")
            if self.path == "/api/join":                     # a phone signs up, passed on by the public page on this Pi
                return self.join()
            if self.path not in ("/api/save", "/api/describe", "/api/site", "/api/delete", "/api/erase", "/api/alert") or not origin \
                    or urlparse(origin).netloc != self.headers.get("Host") \
                    or not self.ours():
                return self.send(403, {"error": "not allowed"})
            try:
                d = json.loads(self.rfile.read(min(40000, int(self.headers["Content-Length"]))))
                if self.path == "/api/describe":
                    return self.send(200, app.describe(str(d["id"]), str(d["title"]), str(d["notes"]), d["public"]))
                if self.path == "/api/site":
                    return self.send(200, app.site(d))
                if self.path == "/api/alert":
                    a, do = app.world.alerts, d.get("do")
                    out = {"code": a.phone.code, "remove": a.phone.remove, "test": a.test}[do]() or {}
                    self.note({"code": "asked for a code to connect a phone", "remove": "disconnected the phone", "test": "sent a test alert"}[do])
                    return self.send(200, out)
                if self.path == "/api/delete":
                    done = app.delete(str(d["id"]))
                    self.note("deleted saved event", d["id"], done.get("title", ""))
                    return self.send(200, done)
                if self.path == "/api/erase":
                    done = app.erase(float(d["start"]), float(d["end"]))
                    self.note("deleted recording from", clock(d["start"]), "to", clock(d["end"]), "samples:", done["samples"])
                    return self.send(200, done)
                done = app.save(float(d["start"]), float(d["end"]), str(d.get("title", "")).strip(), d.get("quake"))
                self.note("saved event", done["id"], done["title"])
                self.send(200, done)
            except (AttributeError, KeyError, TypeError, ValueError) as e:
                self.send(400, {"error": str(e)})
            except OSError as e:
                self.send(500, {"error": f"The files could not be changed: {e}"})

        def join(self):
            if not ipaddress.ip_address(self.client_address[0]).is_loopback:
                return self.send(403, {"error": "not allowed"})
            try:
                d = json.loads(self.rfile.read(min(3000, int(self.headers["Content-Length"]))))
                app.world.alerts.phone.join(d["code"], d["phone"])
                self.note("connected a phone")
                self.send(200, {})
            except Denied as e:
                self.note("refused a phone: " + str(e) + (f" ({e.why})" if e.why else ""))
                self.send(403, {"error": str(e)})
            except (KeyError, TypeError, ValueError):
                self.note("refused a phone: its sign-up could not be read")
                self.send(400, {"error": "This could not be read. Please try again."})
            except OSError:
                self.note("could not save a phone")
                self.send(500, {"error": "The recorder could not save this phone."})
    return H


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    cfg = load_config(sys.argv[1])
    app = App(cfg)
    signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))       # how the system stops the service
    try:
        ThreadingHTTPServer((cfg.get("listen", "127.0.0.1"), cfg.get("web_port", 8080)), handler(app)).serve_forever()
    finally:
        for s in app.sensors:
            s.stop()


if __name__ == "__main__":
    main()
