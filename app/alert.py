"""One phone alert for each newly detected quake or nuclear test, to the phone that signed up on the website (push.py),
or through ntfy when no phone has.

    python3 alert.py /etc/seismo-alert.json       send a test alert

The settings file is for ntfy. It holds the service's key, for ntfy the name of the topic. It exists only on the recorder Pi, only the recorder
can read it, and nothing from it is ever printed. An alert passes through an outside
company, so it holds only public facts about the quake and the chance of an accident: nothing about where this station
is, how far away the quake was or when its waves arrived.

A new service needs one function here, one line in SERVICES and its settings in cmd_alert of seismo-setup.sh.
"""
import json, os, sys, threading, time, urllib.error, urllib.request
from push import Phone

SETTINGS = "/etc/seismo-alert.json"
TITLE = "Seismograph"
FRESH = 86400                                                # an older quake is no news
MOST = 20                                                    # in 24 hours, so that a swarm of aftershocks does not flood the phone


class Refused(Exception):
    """Sending the same again would fail again."""


class Gone(Refused):
    """The phone does not accept alerts from us any more."""


class Stay(urllib.request.HTTPRedirectHandler):
    """An alert goes only to the address it was meant for."""

    def redirect_request(self, *a):
        return None


def post(url, body, headers):
    q = urllib.request.Request(url, body, headers)
    # The messages below leave out what the service answers, because it can repeat a key.
    try:
        with urllib.request.build_opener(Stay).open(q, timeout=20) as r:
            r.read()
    except urllib.error.HTTPError as e:
        if e.code == 429 or e.code >= 500:
            raise OSError(f"the service is busy (code {e.code})") from None
        if e.code in (404, 410):
            raise Gone("the phone does not accept alerts any more") from None
        raise Refused(f"the service refused it (code {e.code})") from None
    except urllib.error.URLError:
        raise OSError("the service could not be reached") from None
    except OSError:                                          # it was sent, but no answer came: twice would be worse than once
        raise Refused("the service did not answer; the alert may have arrived") from None


def ntfy(c, text):
    """https://docs.ntfy.sh/publish, free, no account. Who knows the topic's name can read and send, so it is a password.
    As JSON the name stays out of the address."""
    post("https://ntfy.sh/", json.dumps({"topic": c["topic"], "title": TITLE, "message": text}).encode(), {"Content-Type": "application/json"})


SERVICES = {"ntfy": ntfy}


def settings(path):
    """The settings, or None when alerts are off."""
    try:
        with open(path) as f:
            c = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise Refused("the alert settings could not be read; run: sudo seismo alert") from None
    if not isinstance(c, dict) or c.get("service") not in SERVICES:
        raise Refused("the alert settings are not complete; run: sudo seismo alert")
    return c


def send(c, text):
    try:
        SERVICES[c["service"]](c, text)
    except KeyError:
        raise Refused("the alert settings are not complete; run: sudo seismo alert") from None


def words(q, chance):
    what = "a nuclear test" if q.get("nuclear") else "a quake"
    size = "" if q.get("mag") is None else f", magnitude {q['mag']:.1f}"
    n = 1 / chance
    n = round(n, -2) if n >= 1000 else round(n, -1)
    return (f"Detected {what}{size}: {q['place']}, {time.strftime('%b %d %H:%M', time.gmtime(q['time']))} UTC. "
            f"Chance of an accident: 1 in {n:,.0f}.")


class Alerts:
    """Remembers on disk what was sent, so a restart or an update never repeats an alert."""

    def __init__(self, cfg):
        self.path = cfg.get("alert_file", SETTINGS)
        self.file = os.path.join(cfg["spare_dir"], "alerts.json")
        self.phone = Phone(cfg, post)
        self.error, self.tested, self.lock = "", 0, threading.Lock()
        self.book = {"since": None, "sent": [], "waiting": []}
        try:
            with open(self.file) as f:
                self.book.update(json.load(f))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError):             # what was sent is lost, so start counting from now
            self.error = "the list of sent alerts was damaged and started again"

    def keep(self):
        os.makedirs(os.path.dirname(self.file), exist_ok=True)
        with open(self.file + ".new", "w") as f:
            json.dump(self.book, f)
        os.replace(self.file + ".new", self.file)

    def ready(self):
        """True when alerts are on. Only quakes from after they were turned on count."""
        try:
            on = self.phone.on or settings(self.path) is not None
        except Refused as e:
            self.error = str(e)
            return False
        if not on and self.book["since"] or on and not self.book["since"]:
            self.book.update(since=time.time() if on else None, waiting=[])
            self.keep()
        return on

    def add(self, q, chance):
        """Called once for a quake, when it is detected for the first time."""
        if not self.ready() or q["time"] < max(self.book["since"], time.time() - FRESH):
            return
        # The survey sometimes gives a quake a new name, so its time and place are compared too.
        if any(q["id"] == s["id"] or abs(q["time"] - s["time"]) < 16 and abs(q["lat"] - s["lat"]) < 1 and abs(q["lon"] - s["lon"]) < 1
               for s in self.book["sent"] + self.book["waiting"]):
            return
        self.book["waiting"].append({**{k: q[k] for k in ("id", "time", "lat", "lon")}, "text": words(q, chance)})
        self.keep()

    def send(self, text, tag):
        """To the phone that signed up. Through ntfy only when there is none, so nothing arrives twice."""
        if self.phone.on:
            try:
                return self.phone.send(text, tag)
            except Gone:
                self.phone.remove(lost=time.time())
        c = settings(self.path)
        if not c:
            raise Refused("the phone does not accept alerts any more" if self.phone.book["lost"] else "phone alerts are off")
        send(c, text)

    def flush(self):
        """Sends what is waiting. Without internet it is tried again for a day."""
        now = time.time()
        if not self.ready() or not self.book["waiting"]:
            return
        self.book["sent"] = [s for s in self.book["sent"] if s["time"] > now - 32 * 86400]
        for s in list(self.book["waiting"]):
            state = ""
            if s["time"] < now - FRESH:
                state = "too old"
            elif sum(now - x["at"] < 86400 and x["state"] == "sent" for x in self.book["sent"]) >= MOST:
                state = f"not sent, more than {MOST} in a day"
            else:
                try:
                    self.send(s["text"], s["id"])
                    state, self.error = "sent", ""
                except Refused as e:
                    state = self.error = str(e)
                except OSError as e:
                    self.error = str(e)
                    print("Alert", ascii(s["id"]), "will be tried again:", self.error, flush=True)
                    return
            print("Alert", ascii(s["id"]), state, flush=True)
            self.book["waiting"].remove(s)
            self.book["sent"].append({**{k: s[k] for k in ("id", "time", "lat", "lon")}, "at": now, "state": state})
            self.keep()

    def test(self):
        with self.lock:
            if time.time() - self.tested < 30:
                raise ValueError("Wait half a minute before the next test.")
            self.tested = time.time()
        try:
            self.send(TEST, "test")
            self.error = ""
        except (Refused, OSError) as e:
            self.error = str(e)
            raise ValueError(str(e)) from None

    def status(self):
        try:
            via, error = "phone" if self.phone.on else "ntfy" if settings(self.path) else None, self.error
        except Refused as e:
            via, error = None, str(e)
        return {"on": bool(via), "via": via, "since": self.phone.book["since"], "lost": self.phone.book["lost"], "error": error, "last": max((s["at"] for s in self.book["sent"] if s["state"] == "sent"), default=None)}


TEST = "This is a test. An alert like this comes when a quake is detected."

if __name__ == "__main__":
    try:
        found = settings(sys.argv[1] if len(sys.argv) > 1 else SETTINGS)
        found or sys.exit("Phone alerts are off.")
        send(found, TEST)
        print("Test alert sent.")
    except (Refused, OSError) as e:
        sys.exit(f"Not sent: {e}")
