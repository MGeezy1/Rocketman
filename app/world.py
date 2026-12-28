"""World earthquakes and nuclear tests, and whether our sensors saw them."""
import json, math, os, threading, time, urllib.parse, urllib.request
import numpy as np
import station
from alert import Alerts
from signals import bandpass, settled, unring

FEED = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/2.5_week.geojson"
QUERY = "https://earthquake.usgs.gov/fdsnws/event/1/query?"
HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "traveltimes.json")) as _f:
    TT = json.load(_f)


def distance(lat1, lon1, lat2, lon2):
    """Great-circle distance in degrees."""
    a, b, d = math.radians(lat1), math.radians(lat2), math.radians(lon2 - lon1)
    h = math.sin((b - a) / 2) ** 2 + math.cos(a) * math.cos(b) * math.sin(d / 2) ** 2
    return math.degrees(2 * math.asin(min(1, math.sqrt(h))))


def travel(deg, depth):
    """Seconds until the first P, first S and the surface waves arrive (iasp91 model)."""
    z = min(range(len(TT["depth"])), key=lambda i: abs(TT["depth"][i] - depth))
    out = []
    for k in "PS":
        x = [(d, v) for d, v in zip(TT["deg"], TT[k][z]) if v is not None]
        out.append(float(np.interp(deg, *zip(*x))) if x and x[0][0] <= deg <= x[-1][0] else None)
    return {"P": out[0], "S": out[1], "surface": deg * 111.19 / 3.5}


def everything(geo):
    """Every quake in the USGS list, for the map."""
    out = []
    for f in geo.get("features", []):
        p, (x, y, z) = f["properties"], (f["geometry"]["coordinates"] + [0, 0, 0])[:3]
        url = p.get("url") or ""
        out.append({"id": f["id"], "time": p["time"] / 1000, "mag": p.get("mag"), "place": p.get("place") or "Unknown place",
                    "type": p.get("type") or "earthquake", "nuclear": "nuclear" in (p.get("type") or ""), "lat": y, "lon": x, "depth": z,
                    "url": url if url.startswith("https://earthquake.usgs.gov/") else None})
    return out


def merge(recent, checked, lat, lon, digits=0):
    """The map list: all recent quakes, plus what our sensors showed for the ones that were checked."""
    out = {q["id"]: dict(q, checked=False, done=False, result=None) for q in recent}
    for q in checked:
        r = out.setdefault(q["id"], {k: q.get(k) for k in ("id", "time", "mag", "place", "type", "nuclear", "lat", "lon", "depth", "url")})
        r.update(checked=True, done=bool(q.get("done")), result=q.get("result"))
    for q in out.values():
        q["km"] = round(distance(lat, lon, q["lat"], q["lon"]) * 111.19, digits)
    return sorted(out.values(), key=lambda q: -q["time"])


def parse(geo, lat, lon, near_km=1000):
    """Quakes worth checking: M4.5+ anywhere, smaller ones only if near, all nuclear tests."""
    out = []
    for f in geo.get("features", []):
        p, (x, y, z) = f["properties"], (f["geometry"]["coordinates"] + [0, 0, 0])[:3]
        mag, kind = p.get("mag"), p.get("type") or "earthquake"
        deg = distance(lat, lon, y, x)
        nuclear = "nuclear" in kind
        if not nuclear and (mag is None or mag < 4.5) and (mag is None or deg * 111.19 > near_km):
            continue
        t0, tt = p["time"] / 1000, travel(deg, max(0, z or 0))
        out.append({"id": f["id"], "time": t0, "mag": mag, "place": p.get("place") or "Unknown place",
                    "type": kind, "nuclear": nuclear, "lat": y, "lon": x, "depth": z,
                    "km": round(deg * 111.19), "deg": round(deg, 1), "url": p.get("url"),
                    "arrive": {k: t0 + v if v is not None else None for k, v in tt.items()}})
    return out


# Q(distance in degrees) of the standard magnitude formulas, for a surface source (IASPEI, IS 3.3).
Q_DEG, Q_VAL = (20, 25, 30, 40, 45, 50, 60, 70, 80, 90, 100, 140, 145), (6.1, 6.5, 6.6, 6.4, 6.7, 6.7, 6.9, 6.9, 6.7, 7.0, 7.3, 7.3, 6.8)

def expected(q, wave):
    """Roughly how far the ground here should move, in nanometers, from the size, distance and depth of the event.
    The standard magnitude formulas (IASPEI) turned around. Good to about a factor of 3 either way."""
    m, km, z = q.get("mag"), max(1, q["km"]), max(0, q.get("depth") or 0)
    if m is None:
        return None
    deg = km / 111.19
    if wave == "surface waves":                              # deep quakes and explosions make only weak ones
        m -= min(1.5, max(0, z - 50) / 100) + (1 if q.get("nuclear") else 0)
        return 20 * 10 ** (m - 1.66 * math.log10(deg) - 0.3)
    if km <= 1500:
        r = math.hypot(km, z)
        a = 10 ** (m - 1.11 * math.log10(r) - 0.00189 * r + 2.09)
        return a * (0.3 if wave == "P wave" else 1)
    if not q.get("nuclear") and m > 5:                       # the first waves grow more slowly than the magnitude
        m = 5 + 0.75 * (m - 5)
    return 10 ** (m + 3 - float(np.interp(deg, Q_DEG, Q_VAL)))


def measure(s, wave, b0, b1, lo, hi, step, first):
    """How strong one sensor shook while a wave was due, compared with the 14 minutes before the quake got here."""
    t, v = s.window(first - 900, b1 + 60)
    if len(t) < 100:
        return None
    rate = 1 / np.median(np.diff(t))
    v, ring = settled(t, v), s.ring(first) if hasattr(s, "ring") else None
    v = bandpass(t, unring(t, v, ring) if ring else v, lo, min(hi, 0.45 * rate))

    def rms(p, r):
        e = np.arange(p, r, step)
        i = np.searchsorted(t, np.append(e, r))
        return np.array([math.sqrt(np.mean(v[m:n] ** 2)) if n - m > 0.7 * step * rate else np.nan for m, n in zip(i, i[1:])])

    noise, sig = rms(first - 840, first - 30), rms(b0, b1)
    noise = noise[np.isfinite(noise)]
    if len(noise) < 10 or not np.isfinite(sig).any() or not np.median(noise):
        return None
    k = int(np.nanargmax(sig))
    return {"sensor": s.cfg["name"], "wave": wave, "ratio": round(float(sig[k] / np.median(noise)), 1), "at": round(float(b0 + (k + 0.5) * step), 1)}


def windows(q):
    """When the waves of an event are due here: name, from, to, frequencies and the length of one piece."""
    first, t0, km = q["arrive"]["P"] or q["arrive"]["surface"], q["time"], float(q["km"])
    if km <= 1500:
        return [("main shaking", first - 5, t0 + km / 2.5 + 40, 1.0, 3.0, 3)]
    # A nuclear test is a short, quick knock. Tried on real recordings of the tests in North Korea.
    p = ("P wave", first - 5, first + 25, 1.0, 3.0, 2) if q.get("nuclear") else ("P wave", first - 5, first + 60, 0.5, 2.0, 3)
    return [p, ("surface waves", t0 + km / 4.6, t0 + km / 2.8 + 60, 0.03, 0.1, 20)]


def stronger(q, m, others):
    """Another event whose waves were due at the same moment and should be much stronger here, or None."""
    slow, mine, best = m["wave"] == "surface waves", expected(q, m["wave"]) or 0, None
    for o in others:
        if o["id"] == q["id"] or not (o["arrive"]["P"] or o["arrive"]["surface"]):
            continue
        for w, b0, b1, *_ in windows(o):
            a = expected(o, w) or 0
            ring = 1800 if (o.get("mag") or 0) >= 6.5 else 60   # large quakes go on for longer
            if (w == "surface waves") == slow and b0 <= m["at"] <= b1 + ring and a > max(3 * mine, best[0] if best else 0):
                best = a, {k: o.get(k) for k in ("id", "mag", "place")}
    return best and best[1]


METHOD = 16                                                  # the version that last changed how events are compared


def check(sensors, q):
    """What was predicted and how much our sensors shook then. This alone never makes a detection: a truck shakes them too."""
    first = q["arrive"]["P"] or q["arrive"]["surface"]
    here = [m for m in (measure(s, *w, first) for s in sensors for w in windows(q)) if m]
    if not here:
        return None
    m = max(here, key=lambda m: m["ratio"])
    return {"seen": False, "state": None, "method": METHOD, "ratio": m["ratio"], "sensor": m["sensor"], "wave": m["wave"], "here": here,
            "due": [[w[0], round(float(w[1])), round(float(w[2]))] for w in windows(q)], "abq": None, "tests": [], "chance": None, "pin": None}


def compare(sensors, q, r, ref, others=()):
    """Looks for the waves that the Albuquerque station recorded on our sensors, and decides.

    state: detected   the same waves were here, and our background alone would do that in about 1 of 200 quakes
           different  Albuquerque recorded the quake, but its waves were not found here
           noisy      the same, but our sensors shook much more than usual at that moment, so they could be hidden
           short      the same, but there is too little recording from before to tell
           quiet      Albuquerque recorded nothing clear, so there was nothing to look for
           other      a much stronger quake's waves came through at the same moment
           None       Albuquerque's recording is not here yet
    abq: what that station measured. tests: every comparison that was made. pin: the shaking that was really measured,
    here if there was any, otherwise in Albuquerque."""
    r = {**r, "abq": None, "tests": [], "pin": None}
    deg = distance(station.LAT, station.LON, q["lat"], q["lon"])
    there = {k: v if v is None else q["time"] + v for k, v in travel(deg, max(0, q["depth"] or 0)).items()}
    first = there["P"] or there["surface"]
    t, v = ref.window(first - 3700, q["time"] + q["km"] / 2.5 + 200)
    waves = station.at_station(q, there, t, v)
    if not waves:
        return r
    for m in waves:                                          # a much stronger quake at the same moment gets the credit
        m["rival"] = stronger(q, m, others) if m["seen"] else None
    mine = [m for m in waves if m["seen"] and not m["rival"]]
    clear = [m for m in mine if m["clear"]]
    r["abq"] = {"seen": bool(clear), "waves": [{k: m[k] for k in ("wave", "ratio", "need", "at", "top", "clear", "rival") if k in m} for m in waves]}
    here = q["arrive"]["P"] or q["arrive"]["surface"]
    for s in sensors if mine else ():
        tn, vn = s.window(here - station.DAY - 900, q["time"] + q["km"] / 2.5 + 200)
        if len(tn) < 1000:
            continue
        vn, ring = settled(tn, vn), s.ring(here) if hasattr(s, "ring") else None
        vn = unring(tn, vn, ring) if ring else vn
        r["tests"] += [{"sensor": s.cfg["name"], **x} for x in (station.same_waves(q, there, q["arrive"], m, (t, v), (tn, vn)) for m in mine) if x]
    r["chance"], r["seen"], enough = station.verdict(r["tests"])
    pin = lambda m, by: {"at": m["top"] if m["wave"] == "surface waves" else m["at"], "wave": m["wave"], "by": by}
    if r["seen"]:
        odds = lambda m: (1 + m["alike"][0]) / (1 + m["alike"][1])
        ok = [m for m in r["tests"] if len(r["tests"]) * odds(m) <= station.LIMIT]
        for m in ok:
            m["passed"] = True
        best = min(ok, key=lambda m: (m["wave"] == "surface waves", -m["fit"]))
        return {**r, "state": "detected", "sensor": best["sensor"], "wave": best["wave"], "pin": pin(best, "here")}
    if clear:
        return {**r, "state": "short" if not enough else "noisy" if any(m["loud"] >= station.NOISY for m in r["tests"]) else "different", "pin": pin(next((m for m in clear if m["wave"] != "surface waves"), clear[0]), "abq")}
    return {**r, "state": "other" if any(m["rival"] for m in waves) else "quiet"}


class World(threading.Thread):
    def __init__(self, cfg, sensors):
        super().__init__(daemon=True, name="world")
        self.cfg, self.sensors = cfg, sensors
        self.station = station.Station(cfg["spare_dir"])
        self.file = os.path.join(cfg["spare_dir"], "world.json")
        self.recent, self.known = [], {}
        self.quakes, self.updated, self.error, self.lock = {}, None, "", threading.Lock()
        self.alerts = Alerts(cfg)
        self.nuclear = ""                                    # why the lookup of nuclear tests failed
        try:
            with open(self.file) as f:
                self.quakes = json.load(f)
            with open(self.file + ".map") as f:
                self.recent = json.load(f)
        except (OSError, ValueError):
            pass
        for q in self.quakes.values():                       # results of an older way of comparing are worked out again
            if q.get("result") and q["result"].get("method") != METHOD:
                q["done"] = False

    def get(self, url):
        with urllib.request.urlopen(url, timeout=30) as r:
            return json.load(r)

    def refresh(self):
        # Only public lists are requested. Your location is never sent.
        lat, lon = self.cfg["latitude"], self.cfg["longitude"]
        since = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 30 * 86400))
        feed = self.get(FEED)
        found, recent = parse(feed, lat, lon), everything(feed)
        self.add(found)                                      # the list and the map change together
        self.recent, self.updated, self.error = recent, time.time(), ""
        try:                                                 # a second service, which can fail by itself
            self.add(parse(self.get(QUERY + urllib.parse.urlencode(
                {"format": "geojson", "starttime": since, "eventtype": "nuclear explosion"})), lat, lon))
            self.nuclear = ""
        except Exception as e:
            self.nuclear = f"Nuclear tests not looked up: {e}"

    def add(self, found):
        with self.lock:
            for q in found:
                old = self.quakes.get(q["id"], {})
                same = abs(old.get("time", 0) - q["time"]) < 2 and old.get("km") == q["km"]
                q["result"] = old.get("result") if same else None
                q["done"] = bool(same and old.get("done"))
                self.quakes[q["id"]] = q
            for k in [k for k, q in self.quakes.items() if q["time"] < time.time() - 31 * 86400]:
                del self.quakes[k]

    def check_all(self):
        self.station.prune()
        for q in sorted(self.quakes.values(), key=lambda q: -q["time"]):
            end, now = q["time"] + q["km"] / 2.5 + 180, time.time()
            r = q.get("result")
            # Without Albuquerque's recording nothing is decided, and it is asked for again for 3 days.
            again = r and not r.get("abq") and now - q["time"] < 3 * 86400 and now > r.get("retry", 0)
            if now > end and (again or not q.get("done")):
                if not q.get("done") or not r:
                    r = check(self.sensors, q)
                if r:
                    # Taken out first, because comparing changes them.
                    r = r.get("own") or r
                    here = q["arrive"]["P"] or q["arrive"]["surface"]
                    self.station.load(here - 3720, end + 20)
                    r = {**compare(self.sensors, q, r, self.station, list(self.quakes.values())), "own": r, "retry": now + min(6 * 3600, max(600, now - end))}
                # News only when it is decided for the first time. A new version compares old quakes again without alerts.
                news = r and r["seen"] and not (q.get("result") or {}).get("abq")
                q["result"], q["done"] = r, True
                if news:
                    self.alerts.add(q, r["chance"])
        with self.lock:
            os.makedirs(os.path.dirname(self.file), exist_ok=True)
            for name, data in ((self.file, self.quakes), (self.file + ".map", self.recent)):
                with open(name + ".new", "w") as f:
                    json.dump(data, f)
                os.replace(name + ".new", name)

    def run(self):
        wait, tuned = 15, 0
        while True:
            try:
                if time.time() - tuned > 6 * 3600:
                    tuned = time.time()
                    for s in self.sensors:
                        s.tune()
            except Exception as e:
                print("Could not measure the ringing:", e, flush=True)
            try:
                self.refresh()
                wait = 300
            except Exception as e:                    # offline: keep going with what we have
                self.error = f"World list not updated: {e}"
            try:
                self.check_all()
            except Exception as e:
                self.error = f"Could not check a quake: {e}"
            try:
                self.alerts.flush()
            except Exception as e:
                print("Alerts:", type(e).__name__, flush=True)
            self.station.ask(time.time() - 86400, time.time())   # for telling steps and doors from quakes
            time.sleep(wait)                          # after a failed start, again soon: the clock may not be set yet
            wait = min(300, wait * 2)

    def map(self):
        with self.lock:
            return merge(self.recent, self.quakes.values(), self.cfg["latitude"], self.cfg["longitude"])

    def list(self):
        """The same events as the map, with the times their waves arrive. Only the ones worth checking are compared
        with our sensors, because many small and distant quakes would bring false matches."""
        return [self.arrivals(q) for q in self.map()]

    def arrivals(self, q):
        key = q["id"], q["time"], q["depth"], q["lat"], q["lon"]
        if key not in self.known:
            deg = distance(self.cfg["latitude"], self.cfg["longitude"], q["lat"], q["lon"])
            if len(self.known) > 5000:
                self.known.clear()
            self.known[key] = {k: v if v is None else round(q["time"] + v, 1) for k, v in travel(deg, max(0, q["depth"] or 0)).items()}
        r = q.get("result")
        return {**q, "arrive": self.known[key], "result": r and {k: v for k, v in r.items() if k not in ("own", "retry")}}

    def find(self, event):
        return next((q for q in self.list() if q["id"] == event), None)
