#!/usr/bin/env python3
"""Space data for the home page: rocket launches, the space station's orbit, who is in space, and
the hourly weather for Albuquerque. The city centre is used, never the station's position.
Each source is asked on its own slow timer, so visitors cause no requests. Needs only Python 3."""
import gzip, json, threading, time, urllib.request

LL = "https://ll.thespacedevs.com/2.3.0/"                # allows 15 requests an hour
CITY = "latitude=35.084&longitude=-106.651"
NOT_CREW = "Non-Human"                                   # the list also counts a car's mannequin and a dog


def launches(d):
    return [{"name": x["name"], "time": x["net"], "near": {"SEC": "second", "MIN": "minute", "HR": "hour"}.get(x["net_precision"]["abbrev"]),
             "status": x["status"]["abbrev"]} for x in d["results"]]


def people(d):
    return [{"name": p["name"], "agency": p["agency"]["abbrev"]} for p in d["results"] if p["type"]["name"] != NOT_CREW]


def orbit(text):
    a, b = [x.strip() for x in text.splitlines() if x[:2] in ("1 ", "2 ")]
    if len(a) != 69 or len(b) != 69:
        raise ValueError("bad orbit")
    return [a, b]


def weather(d):
    h = d["hourly"]
    return {"time": h["time"], "cloud": h["cloud_cover"], "wind": h["wind_speed_10m"],
            "temp": h["temperature_2m"], "rain": h["precipitation_probability"]}


# name: (address, seconds between requests, what to keep of the answer, is it JSON)
SOURCES = {
    "launches": (LL + "launches/upcoming/?limit=8&mode=list", 1200, launches, True),
    "people": (LL + "astronauts/?in_space=true&limit=30&mode=list", 43200, people, True),
    "iss": ("https://celestrak.org/NORAD/elements/gp.php?CATNR=25544&FORMAT=TLE", 21600, orbit, False),
    "weather": (f"https://api.open-meteo.com/v1/forecast?{CITY}&hourly=cloud_cover,wind_speed_10m,temperature_2m,"
                "precipitation_probability&wind_speed_unit=mph&temperature_unit=fahrenheit&timeformat=unixtime&forecast_days=3",
                3600, weather, True)}


def get(url):
    r = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; home-page)"})
    with urllib.request.urlopen(r, timeout=60) as f:
        return f.read(2_000_000).decode()


class Space:
    def __init__(self, get=get):
        self.get, self.have, self.due, self.lock = get, {}, dict.fromkeys(SOURCES, 0), threading.Lock()
        self.misses = 0                                  # failed weather requests in a row

    def refresh(self, now):
        for name, (url, every, keep, is_json) in SOURCES.items():
            if now < self.due[name]:
                continue
            try:
                text = self.get(url)
                got = {"at": now, "data": keep(json.loads(text) if is_json else text)}
                with self.lock:
                    self.have[name] = got
                self.due[name] = now + every
                if name == "weather":
                    self.misses = 0
            except Exception as e:                       # keep the last good answer and ask again later
                print("space data:", name, type(e).__name__, flush=True)
                wait = 900
                if name == "weather":                    # 2 minutes, then 4, 8 and 15
                    wait = min(900, 120 * 2 ** self.misses)
                    self.misses += 1
                self.due[name] = now + min(every, wait)

    def run(self):
        while True:
            self.refresh(time.time())
            time.sleep(30)

    def body(self):
        with self.lock:
            return gzip.compress(json.dumps(self.have, separators=(",", ":")).encode(), 5)
