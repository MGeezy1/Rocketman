#!/usr/bin/env python3
"""Shows the program with simulated sensors: python3 demo.py, then open http://localhost:8080"""
import json, os, pty, sys, tempfile, threading, time, tty
from http.server import ThreadingHTTPServer
import numpy as np
from recorder import PER, pack
from seismograph import App, handler
from world import World, parse
import public, station, website

RATE = {"MEL1": 8.7, "MEL2": 8.7}


def quakes(now):
    """Made-up events, clearly marked as demo ones."""
    f = lambda i, ago, mag, place, lat, lon, z, kind="earthquake": {
        "id": i, "properties": {"mag": mag, "place": "Demo: " + place, "time": (now - ago) * 1000, "type": kind},
        "geometry": {"coordinates": [lon, lat, z]}}
    return {"features": [
        f("d1", 3300, 6.8, "off the coast of Chile", -31.5, -71.9, 25), f("d2", 30000, 3.1, "near Socorro, New Mexico", 34.1, -106.9, 6),
        f("d3", 9000, 4.7, "Tonga", -20.1, -174.4, 100), f("d4", 40000, 5.1, "test site", 41.3, 129.1, 0, "nuclear explosion"),
        f("d5", 60000, 5.4, "Japan", 38.2, 142.9, 35), f("d6", 78000, 4.9, "Greece", 37.5, 21.2, 12)]}


def shake(t, sta, events, seed, quiet=1, sizes={"d1": 420, "d2": 260, "d4": 60, "d5": 45}):
    r = np.random.default_rng(seed)
    n = np.convolve(r.normal(0, 9, len(t) + 8), np.ones(5) / 5, "same")[:len(t)]
    v = n * quiet + 14 * quiet * np.sin(2 * np.pi * t / 6.1 + np.sin(t / 47)) * (1 + .5 * np.sin(t / 131))
    amp = 1.0 if sta == "MEL2" else 0.75
    for q in events:
        big = sizes.get(q["id"], 0) * amp
        for k, a, per, dur in (("P", .35, 1.1, 60), ("S", .5, 3 if q["km"] > 1500 else .7, 90), ("surface", 1, 19 if q["km"] > 1500 else .9, 420 if q["km"] > 1500 else 25)):
            x = t - (q["arrive"][k] or 9e18)
            v = v + np.where(x > 0, big * a * np.minimum(x / dur * 4, 1) * np.exp(-np.maximum(x, 0) / dur) * np.sin(2 * np.pi * x / per * (1 + np.clip(x, 0, 900) / 3000)), 0)
    return np.clip(np.round(v), -32767, 32767).astype(int)


def main(port=8080, hours=24):
    base = tempfile.mkdtemp(prefix="seismo-demo-")
    now = time.time()
    cfg = {"demo": True, "place": "Albuquerque, NM", "latitude": 35.08, "longitude": -106.65, "data_dir": base + "/drive/recordings",
           "spare_dir": base + "/sd", "keys_dir": base + "/keys", "web_port": port, "sensors": []}
    feed = quakes(now)
    ev = parse(feed, cfg["latitude"], cfg["longitude"])
    World.get = lambda self, url: feed if "summary" in url else {"features": []}
    there = parse(feed, station.LAT, station.LON)

    def fetch(self, a, b):                                   # a made-up Albuquerque recording: the same quakes, quieter
        t = np.arange(a, min(b, time.time() - 20), 0.1)
        v = shake(t, "MEL2", there, int(a), 5, {"d1": 16800, "d2": 10400, "d4": 2400, "d5": 1800, "d6": 900})
        c = {"station": "ANMO", "channel": "BHZ"}
        return b"".join(pack(c, i // PER, t[i], 10, v[i:i + PER]) for i in range(0, len(t), PER))
    station.Station.fetch = fetch
    masters = {}
    for name, sta, cha in (("Vertical", "MEL2", "MHZ"), ("Horizontal", "MEL1", "MH1")):
        m, s = pty.openpty()
        tty.setraw(m); tty.setraw(s)
        masters[sta] = m
        cfg["sensors"].append({"name": name, "station": sta, "channel": cha, "port": os.ttyname(s), "baud": 9600})
    app = App(cfg, start=False)
    for c in cfg["sensors"]:                                 # a day of past recordings
        t = np.arange(now - hours * 3600, now, 1 / RATE[c["station"]])
        v = shake(t, c["station"], ev, 1)
        for ago, secs in ((430, 22), (370, 9), (340, 5), (8000, 25), (50000, 20)):   # somebody walks by and closes doors
            k = (t > now - ago) & (t < now - ago + secs)
            v[k] += (np.random.default_rng(ago).normal(0, 260, k.sum()) * np.hanning(k.sum())).astype(int)
        for i in range(0, len(t), PER):
            app.store.append(c, t[i], pack(c, i // PER, t[i], RATE[c["station"]], v[i:i + PER]))

    def feedsensor(sta, i):
        k = 0
        while True:
            t = now + k / RATE[sta]
            time.sleep(max(0, t - time.time()))
            os.write(masters[sta], b"%06d\n\r" % shake(np.array([t]), sta, ev, k * 2 + i)[0])
            k += 1
    for i, sta in enumerate(masters):
        threading.Thread(target=feedsensor, args=(sta, i), daemon=True).start()
    for s in app.sensors:
        s.start()
    app.world.start()
    time.sleep(2)                                            # let the made-up world list load
    for q, title, public_too in ((ev[0], "Demo: large quake off Chile", True), (ev[1], "Demo: small quake near Socorro", True),
                                 (ev[3], "Demo: private event", False)):
        a = q["arrive"]["P"] - 120
        e = app.save(a, min(now, (q["arrive"]["surface"] or a) + 900), title, q["id"])
        app.describe(e["id"], title, "This is a made-up capture that shows where your own write-up goes.\n\n"
                     "Describe what you saw, what you think caused it, and what you were doing at the time.", public_too)
    view = ThreadingHTTPServer(("127.0.0.1", port + 1), public.handler(public.Public(cfg)))
    site = ThreadingHTTPServer(("127.0.0.1", port + 2), website.handler(website.Relay("127.0.0.1", port + 1)))
    for s in (view, site):
        threading.Thread(target=s.serve_forever, daemon=True).start()
    print(f"Demo running: open http://localhost:{port}, website http://localhost:{port + 2}   (Ctrl+C to stop)", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), handler(app)).serve_forever()


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 8080)
