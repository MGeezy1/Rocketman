#!/usr/bin/env python3
"""The public, view-only page: public.py /etc/seismo.json

Runs apart from the recorder, so visitors can never slow down or stop recording.
It only reads finished recordings, so it shows data about 15 seconds late. It has no
way to save or change anything. The one thing it passes on to the recorder is a phone that
signs up for alerts, and the recorder refuses that without a code from the home screen. It never gives out where the station is: no position,
and no distances or arrival times either, because a few of those together give the position."""
import gzip, json, os, sys, threading, time
from collections import OrderedDict
from http.server import ThreadingHTTPServer
from recorder import load_config
from seismograph import FILTERS, App
from push import public_key
from website import Pages, pass_on
from world import distance, merge

SPANS = (60, 120, 300, 600, 900, 1800, 3600, 21600, 86400)
DAYS = 8                                     # how far back visitors can look
ABQ = (35.08, -106.65)                       # Albuquerque. Visitors may know that the station is near it, and no more
NEAR = "Near Albuquerque, NM"
WAIT = 9000                                  # seconds until any quake's result is shown, however near or far it was


class Public:
    def __init__(self, cfg):
        # The real position is dropped here, so nothing below can give it away.
        self.cfg = {**cfg, "latitude": 0, "longitude": 0}
        self.app = App(self.cfg, start=False)
        self.world = os.path.join(cfg["spare_dir"], "world.json")
        self.cache, self.lock, self.slots = OrderedDict(), threading.Lock(), threading.Semaphore(2)

    def cached(self, key, seconds, make):
        with self.lock:
            hit = self.cache.get(key)
            if hit and time.time() - hit[0] < seconds:
                self.cache.move_to_end(key)
                return hit[1]
        if not self.slots.acquire(timeout=8):
            raise TimeoutError
        try:
            with self.lock:
                hit = self.cache.get(key)
            if hit and time.time() - hit[0] < seconds:
                return hit[1]
            body = gzip.compress(json.dumps(make(), separators=(",", ":")).encode(), 5)
            with self.lock:
                self.cache[key] = (time.time(), body)
                while len(self.cache) > 200:
                    self.cache.popitem(last=False)
            return body
        finally:
            self.slots.release()

    def status(self):
        now, out = time.time(), []
        for s in self.app.sensors:
            t, _ = s.window(now - 120, now)
            out.append({"name": s.cfg["name"], "station": s.cfg["station"], "error": "",
                        "state": "Recording" if len(t) else "No recent data"})
        return {"public": True, "now": now, "demo": self.cfg.get("demo", False), "place": NEAR,
                "sensors": out,
                "world": {"updated": True, "error": ""}}

    def checked(self):
        try:
            with open(self.world) as f:
                return list(json.load(f).values())
        except (OSError, ValueError):
            return []

    def quakes(self):
        """The world list, the same for a station anywhere. Small quakes are compared with our sensors only
        when they are near, so which ones were compared, or are kept after a week, would show the region."""
        try:
            with open(self.world + ".map") as f:
                recent = json.load(f)
        except (OSError, ValueError):
            recent = []
        checked = [q for q in self.checked() if q.get("nuclear") or (q.get("mag") or 0) >= 4.5]
        out = merge(recent, checked, 0, 0)
        for q in out:
            del q["km"]
            q["done"], r = q["done"] and time.time() > q["time"] + WAIT, q["result"]
            q["result"] = self.shown(q, r) if r and q["done"] else None
        return out

    def shown(self, q, r):
        """What our sensors measured, and how it was decided. Times, distances, kinds of waves and the number of
        comparisons are left out, because they depend on where the station is."""
        out = {k: r[k] for k in ("seen", "ratio", "sensor")}
        if "state" in r:
            out.update(state=r["state"], chance=r["chance"], fit=max((m["fit"] for m in r["tests"] if m.get("passed") or not r["seen"]), default=None),
                       both=len({m["sensor"] for m in r["tests"] if m.get("passed")}) > 1, abq_km=self.km(q),
                       abq=max((m["ratio"] for m in r["abq"]["waves"]), default=0) if r["abq"] else None, abq_seen=bool(r["abq"] and r["abq"]["seen"]))
        return out

    def km(self, q):
        """How far it was from Albuquerque."""
        return int(round(distance(*ABQ, q["lat"], q["lon"]) * 111.19, -1))

    def site(self):
        return {**self.app.site(), "place": NEAR, "demo": self.cfg.get("demo", False)}

    def captures(self):
        """Only events marked for the website, and only the parts meant for visitors."""
        out = []
        for e in self.app.saved():
            if e.get("public") is not True:
                continue
            c, q = {k: e.get(k) for k in ("id", "title", "notes", "start", "end")}, e.get("quake")
            if q:
                c["quake"] = {k: q.get(k) for k in ("mag", "place", "time", "type", "nuclear")}
            out.append(c)
        return out

    def capture(self, q):
        for e in self.app.saved():
            if e["id"] == q["id"] and e.get("public") is True:
                return self.app.capture(e)
        raise LookupError

    def traces(self, q):
        a, b, flt = int(q["start"]), int(q["end"]), q.get("filter", "none")
        now = time.time()
        if b - a not in SPANS or b % 10 or flt not in FILTERS or not now - DAYS * 86400 <= a < b <= now + 20:
            raise ValueError
        spec = q.get("spec") != "0"
        return self.cached(("t", a, b, flt, spec), 3600 if b < now - 120 else 10, lambda: self.app.traces(a, b, 1000, flt, spec, b - a < 600))


def handler(pub):
    make = {"/api/status": (10, lambda q: pub.status()), "/api/quakes": (60, lambda q: pub.quakes()),
            "/api/map": (60, lambda q: pub.quakes()),
            "/api/site": (30, lambda q: pub.site()), "/api/captures": (30, lambda q: pub.captures()),
            "/api/capture": (30, pub.capture), "/api/alerts": (10, lambda q: {"key": public_key(pub.cfg)})}

    class H(Pages):
        def join(self, body):
            return pass_on("127.0.0.1", pub.cfg.get("web_port", 8080), "/api/join", body)

        def data(self, path, q):
            try:
                if path == "/api/traces":
                    return 200, pub.traces(q)
                seconds, f = make[path]
                return 200, pub.cached((path, q.get("id")), seconds, lambda: f(q))
            except (KeyError, ValueError, OverflowError):
                return 400, b""
            except LookupError:
                return 404, b""
            except TimeoutError:
                return 503, b""
    return H


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    cfg = load_config(sys.argv[1])
    # Normally only this Pi can reach the port. With the website on another Pi, setup sets
    # SEISMO_LISTEN and tells the system to refuse every other address.
    where = (os.environ.get("SEISMO_LISTEN", "127.0.0.1"), cfg.get("public_port", 8081))
    ThreadingHTTPServer(where, handler(Public(cfg))).serve_forever()


if __name__ == "__main__":
    main()
