"""Reads the seismometers and stores what they send as standard miniSEED files."""
import json, os, re, shutil, struct, threading, time
from collections import deque
from datetime import datetime, timezone
import numpy as np
from signals import ringing, settled

REC = 512                      # bytes per miniSEED record
UNSET = 1798156800             # Dec 25, 2026: a clock before this has not been set since the Pi started
PER = 96                       # 32-bit samples that fit in one record
LINE = re.compile(rb"^\s*([+-]?\d{1,6})\s*$")
HEAD = np.dtype([("seq", "S6"), ("q", "S1"), ("_", "S1"), ("sta", "S5"), ("loc", "S2"),
                 ("cha", "S3"), ("net", "S2"), ("year", ">u2"), ("day", ">u2"),
                 ("h", "u1"), ("m", "u1"), ("s", "u1"), ("u", "u1"), ("frac", ">u2"),
                 ("n", ">u2"), ("fac", ">i2"), ("mul", ">i2"), ("fl", "V3"), ("nb", "u1"),
                 ("corr", ">i4"), ("off", ">u2"), ("b1", ">u2"),
                 ("t1000", ">u2"), ("next1000", ">u2"), ("enc", "u1"), ("order", "u1"),
                 ("len", "u1"), ("r0", "u1"),
                 ("t100", ">u2"), ("next100", ">u2"), ("rate", ">f4"), ("r1", "V4"), ("pad", "V60")])
DATA = np.dtype([("h", HEAD), ("d", ">i4", (PER,))])
assert HEAD.itemsize == 128 and DATA.itemsize == REC


def utc(t):
    return datetime.fromtimestamp(t, timezone.utc)


def set_start(h, t):
    ticks = round(t * 10000)
    d = utc(ticks // 10000)
    h["year"], h["day"] = d.year, d.timetuple().tm_yday
    h["h"], h["m"], h["s"], h["frac"] = d.hour, d.minute, d.second, ticks % 10000


def without(records, a, b):
    """The records with every sample from a to b taken out, and how many samples that was.
    A record that is only partly inside is cut, and its other samples keep their times."""
    t0, rate, n = unpack(records)
    step = 1 / np.where(rate > 0, rate, 1)
    out, gone, at = [], 0, 0
    for i in np.flatnonzero((t0 <= b) & (t0 + (n - 1) * step >= a)):
        t = t0[i] + np.arange(n[i]) * step[i]
        first, last = int(np.searchsorted(t, a)), int(np.searchsorted(t, b, "right"))
        if first == last:
            continue
        out.append(records[at:i])
        for x, y in ((0, first), (last, int(n[i]))):
            if y > x:
                r = records[i:i + 1].copy()
                r["d"][:] = 0
                r["d"][0, :y - x] = records["d"][i, x:y]
                r["h"]["n"] = y - x
                set_start(r["h"], t[x])
                out.append(r)
        gone, at = gone + last - first, i + 1
    out.append(records[at:])
    return np.frombuffer(b"".join(x.tobytes() for x in out), DATA), gone     # joined as bytes: numpy would change the byte order


def pack(cfg, seq, t0, rate, values):
    """One miniSEED 2 record: 32-bit integers, big-endian, with the exact sample rate."""
    r = np.zeros(1, DATA)
    h = r["h"]
    set_start(h, t0)
    h["seq"], h["q"], h["_"] = b"%06d" % (seq % 1000000), b"D", b" "
    h["sta"], h["loc"] = cfg["station"].ljust(5).encode(), b"  "
    h["cha"], h["net"] = cfg["channel"].encode(), cfg.get("network", "XX").ljust(2).encode()
    h["n"], h["fac"], h["mul"] = len(values), max(1, round(rate)), 1
    h["nb"], h["off"], h["b1"] = 2, 128, 48
    h["t1000"], h["next1000"], h["enc"], h["order"], h["len"] = 1000, 56, 3, 1, 9
    h["t100"], h["rate"] = 100, rate
    r["d"][0, :len(values)] = values
    return r.tobytes()


def unpack(a):
    """Start times, rates and counts of an array of records."""
    h = a["h"]
    base = (h["year"].astype("i8") - 1970).astype("datetime64[Y]").astype("datetime64[s]").astype("i8")
    t = (base + (h["day"].astype("i8") - 1) * 86400 + h["h"].astype("i8") * 3600
         + h["m"].astype("i8") * 60 + h["s"].astype("i8") + h["frac"].astype("f8") / 1e4)
    return t, h["rate"].astype("f8"), h["n"].astype("i8")


class Clock:
    """Turns jittery arrival times into evenly spaced sample times.

    The sensors do not say when they measured a sample, and their rate is only
    roughly known, so the rate is measured first and then followed slowly."""
    WARM = 20.0

    def __init__(self):
        self.period = None
        self.rate = None
        self.steps = deque(maxlen=12)
        self.reset()

    def reset(self):
        self.next, self.warm = None, []

    def drifted(self):
        """True when the newest readings come evenly, but much faster or slower than before: somebody changed the
        sensor's rate. After a pause of the computer they come unevenly, which is not a new rate."""
        s = sorted(np.diff(self.steps))
        return len(s) == 11 and s[1] > 0.6 * s[5] and s[9] < 1.6 * s[5] and not 0.8 < s[5] / self.period < 1.25

    def add(self, t, v):
        """Returns a list of (sample time, value, starts_new_segment)."""
        early = self.finish() if self.warm and abs(t - self.warm[-1][0]) > 5 else []
        self.steps.append(t)
        if self.next is not None:
            err = t - self.next
            if abs(err) > max(1.0, 4 * self.period) or abs(err) > 2 * self.period and self.drifted():   # data gap, clock step or new rate
                early += self.finish()
            else:
                at = self.next + 0.02 * err
                self.period += 1e-4 * err
                self.next = at + self.period
                return [(at, v, False)]
        self.warm.append((t, v))
        ts = np.array([x[0] for x in self.warm])
        if len(ts) < 20 or ts[-1] - ts[0] < self.WARM:
            return early
        return early + self.settle()

    def finish(self):
        """What is waiting for the rate to be measured. Nothing should be lost when recording stops."""
        ts = [x[0] for x in self.warm]
        out = self.settle() if len(ts) >= 20 and ts[-1] - ts[0] > 2 else []
        self.reset()
        return out

    def settle(self):
        ts = np.array([x[0] for x in self.warm])
        p, t0 = np.polyfit(np.arange(len(ts)), ts, 1)
        self.period = float(p)
        if self.rate is None or abs(self.rate * p - 1) > 0.005:
            self.rate = round(1 / p, 3)
        out = [(t0 + i * p, x[1], i == 0) for i, x in enumerate(self.warm)]
        self.next, self.warm = t0 + len(out) * p, []
        return out


class Store:
    """Day files on the USB drive, or on the SD card while the drive is missing."""

    def __init__(self, cfg):
        self.main, self.spare = cfg["data_dir"], cfg["spare_dir"]
        self.mount = cfg.get("mount")
        self.keep = float(cfg.get("days_to_keep", 0))

    def drive_ok(self):
        return not self.mount or os.path.ismount(self.mount)

    def drive_expected(self, fstab="/etc/fstab"):
        """False until 'seismo drive' has been run. Then the SD card is the normal place."""
        try:
            with open(fstab) as f:
                return any(line.split()[1:2] == [self.mount] for line in f)
        except OSError:
            return False

    def path(self, root, c, t):
        d = utc(t)
        n = c.get("network", "XX")
        return os.path.join(root, str(d.year), n, c["station"], c["channel"] + ".D",
                            f"{n}.{c['station']}..{c['channel']}.D.{d.year}.{d.timetuple().tm_yday:03d}")

    def mend(self, c):
        """Takes empty blocks, which a power cut can leave behind, out of the newest two day files."""
        for root in dict.fromkeys((self.main, self.spare)):
            folder = os.path.dirname(self.path(root, c, 0).replace("1970", str(utc(time.time()).year)))
            try:
                for p in sorted(os.path.join(folder, f) for f in os.listdir(folder) if re.search(r"\.\d{3}$", f))[-2:]:
                    d = np.fromfile(p, DATA, count=os.path.getsize(p) // REC)
                    good = d["h"]["q"] == b"D"
                    if good.any() and not good.all():
                        with open(p + ".new", "wb") as f:
                            f.write(d[good].tobytes())
                            f.flush()
                            os.fsync(f.fileno())
                        os.replace(p + ".new", p)
            except OSError:                                  # the reader skips such blocks anyway
                pass

    def rings(self, station, new=None):
        """The notes a sensor has rung on, as [since, [frequency, damping] or None], oldest first. new adds one."""
        path = os.path.join(self.spare, "ringing.json")
        try:
            with open(path) as f:
                known = json.load(f)
        except (OSError, ValueError):
            known = {}
        if new:
            known.setdefault(station, []).append(new)
            os.makedirs(self.spare, exist_ok=True)
            with open(path + ".new", "w") as f:
                json.dump(known, f)
            os.replace(path + ".new", path)
        return known.get(station, [])

    def append(self, c, t, data):
        for root in ([self.main] if self.drive_ok() else []) + [self.spare]:
            p = self.path(root, c, t)
            try:
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "ab") as f:
                    if f.tell() % REC:                       # half a record after a power cut
                        f.truncate(f.tell() // REC * REC)
                    f.write(data)
                return root
            except OSError:
                if root == self.spare:
                    raise

    def read(self, c, a, b):
        """Records that touch the time span a..b, oldest first."""
        out, day = [], int((a - 200) // 86400)
        while day * 86400 <= b:
            for root, code in [(r, x) for r in (self.main, self.spare) for x in (c["channel"], *c.get("old_channels", []))]:
                try:
                    n = os.path.getsize(p := self.path(root, {**c, "channel": code}, day * 86400)) // REC
                    if n:
                        m = np.memmap(p, DATA, "r", shape=(n,))
                        t, r, k = unpack(m)
                        out.append(np.array(m[(m["h"]["q"] == b"D") & (r > 0) & (t <= b) & (t + k / np.where(r > 0, r, 1) >= a)]))
                except OSError:
                    pass
            day += 1
        if not out:
            return np.zeros(0, DATA)
        out = np.concatenate(out)
        return out[np.argsort(unpack(out)[0], kind="stable")]

    def erase(self, c, a, b):
        """Takes the samples from a to b out of the day files. Returns how many there were."""
        if self.drive_expected() and not self.drive_ok():
            raise ValueError("The drive is not connected, so its recordings cannot be deleted.")
        gone = 0
        for day in range(int((a - 200) // 86400), int(b // 86400) + 1):
            for root, code in [(r, x) for r in dict.fromkeys((self.main, self.spare)) for x in (c["channel"], *c.get("old_channels", []))]:
                p = self.path(root, {**c, "channel": code}, day * 86400)
                if not os.path.exists(p):
                    continue
                kept, n = without(np.fromfile(p, DATA, count=os.path.getsize(p) // REC), a, b)
                if n and len(kept):
                    try:                                     # the old file stays until the new one is complete
                        with open(p + ".new", "wb") as f:
                            f.write(kept.tobytes())
                            f.flush()
                            os.fsync(f.fileno())
                        os.replace(p + ".new", p)
                    except OSError:
                        if os.path.exists(p + ".new"):
                            os.remove(p + ".new")
                        raise
                elif n:
                    os.remove(p)
                gone += n
        return gone

    def prune(self):
        """Deletes day files past days_to_keep. 0 keeps everything. Saved events stay."""
        if self.keep <= 0:
            return
        old = time.time() - (self.keep + 1) * 86400
        for root in (self.main, self.spare):
            for base, _, files in os.walk(root):
                for f in files:
                    m = re.fullmatch(r"\w+\.\w+\.\.\w{3}\.D\.(\d{4})\.(\d{3})", f)
                    if m and datetime.strptime(" ".join(m.groups()), "%Y %j").replace(
                            tzinfo=timezone.utc).timestamp() < old:
                        os.remove(os.path.join(base, f))

    def free(self):
        root = self.main if self.drive_ok() else self.spare
        os.makedirs(root, exist_ok=True)
        return shutil.disk_usage(root).free


def fix_channels(cfg):
    """Corrects a band code set from a wrongly measured rate: S needs 10 samples a second or more,
    M is below that. The old code is remembered, so earlier recordings stay readable."""
    changed = False
    for c in cfg["sensors"]:
        newest = None
        for root in (cfg["data_dir"], cfg["spare_dir"]):
            for base, _, files in os.walk(root):
                if os.path.basename(base) == c["channel"] + ".D" and os.path.basename(os.path.dirname(base)) == c["station"]:
                    for p in (os.path.join(base, f) for f in files):
                        if os.path.getsize(p) >= REC and (not newest or os.path.getmtime(p) > os.path.getmtime(newest)):
                            newest = p
        if newest:
            d = np.fromfile(newest, DATA, count=os.path.getsize(newest) // REC)
            rate = float(np.median(unpack(d)[1]))
            code = ("M" if rate < 10 else "S") + c["channel"][1:]
            if c["channel"][0] in "MS" and code != c["channel"]:
                c["old_channels"] = [x for x in dict.fromkeys([c["channel"], *c.get("old_channels", [])]) if x != code]
                c["channel"], changed = code, True
    return changed


def flip_sensors(cfg):
    """Vertical becomes horizontal and the other way round. Each signal keeps its station code (MEL1 or
    MEL2) and its recordings. Only its name and channel code change, so doing it again undoes it."""
    names = {"Vertical": ("Horizontal", "H1"), "Horizontal": ("Vertical", "HZ")}
    if sorted(c["name"] for c in cfg["sensors"]) != ["Horizontal", "Vertical"]:
        return False
    for c in cfg["sensors"]:
        c["name"], end = names[c["name"]]
        code = c["channel"][0] + end
        c["old_channels"] = [x for x in dict.fromkeys([c["channel"], *c.get("old_channels", [])]) if x != code]
        c["channel"] = code
    cfg["sensors"].sort(key=lambda c: c["name"], reverse=True)          # vertical first
    try:                                                                # the names in the finished quake checks
        path = os.path.join(cfg["spare_dir"], "world.json")
        with open(path) as f:
            world = json.load(f)
        for q in world.values():
            if q.get("result"):
                for x in (q["result"], q["result"].get("other")):
                    if x:
                        x["sensor"] = names[x["sensor"]][0]
        with open(path + ".new", "w") as f:
            json.dump(world, f)
        os.replace(path + ".new", path)
    except (OSError, ValueError, KeyError):
        pass
    return True


class Sensor(threading.Thread):
    """One seismometer on one USB serial port."""
    QUIET = 15.0                                             # seconds without a reading before the port is reopened
    LIVE = 240                                               # seconds of samples kept in memory

    def __init__(self, cfg, store):
        super().__init__(daemon=True, name=cfg["name"])
        self.cfg, self.store, self.lock = cfg, store, threading.Lock()
        self.clock, self.seg, self.seq = Clock(), [], 0
        self.pace = None                                     # the rate of the samples in seg
        self.last = self.value = None
        self.recent = deque(maxlen=60000)                    # for the live screen
        self.bad = self.count = self.reopened = 0
        self.born = time.time()
        self.stopping = False
        self.state, self.error, self.where = "Starting", "", None

    def run(self):
        import serial
        self.store.mend(self.cfg)
        patience, mute = self.QUIET, False
        while True:
            try:
                with serial.Serial(self.cfg["port"], self.cfg.get("baud", 9600), timeout=min(2, self.QUIET / 4),
                                   exclusive=True) as port:
                    buf = b""
                    if not mute:
                        self.state, self.error = "Waiting for data", ""
                    port.reset_input_buffer()
                    skip, opened, had = True, time.monotonic(), self.count       # first line may be cut short
                    heard = opened
                    while True:
                        chunk = port.read(max(1, port.in_waiting))
                        now, before = time.time(), self.count
                        buf += chunk
                        *lines, buf = re.split(rb"[\r\n]+", buf)
                        buf = buf[-64:]
                        for ln in lines:
                            if skip:
                                skip = False
                            elif ln:
                                self.line(now, ln)
                        if self.count > before:
                            heard, patience, mute = time.monotonic(), self.QUIET, False
                        quiet = time.monotonic() - heard
                        if quiet > self.QUIET / 3 and (self.count > had or self.last):
                            self.state = "No data"
                        if quiet > patience:
                            break
                    # Open, but silent. Some USB adapters start again when the port is closed for a moment.
                    self.keep(self.clock.finish())
                    self.flush()
                    self.state, self.error = "No data", "the port is open, but no readings arrive"
                    self.reopened, mute = self.reopened + 1, True
                    patience = min(4 * self.QUIET, 2 * patience)
                    try:
                        port.dtr = port.rts = False
                    except OSError:                          # not every port has these lines
                        pass
            except Exception as e:                           # also termios.error: this thread must never end
                self.keep(self.clock.finish())
                self.flush()
                self.state, self.error, mute = "Not connected", str(e), False
                time.sleep(3)
            else:
                time.sleep(1)

    def ring(self, t):
        """The note this sensor rang on at time t, or None. A change, like damping added later, starts a new entry."""
        known = self.store.rings(self.cfg["station"])
        return next((r for since, r in reversed(known) if since <= t), known[0][1] if known else None)

    def tune(self):
        """Measures the ringing from the last 12 hours."""
        now = time.time()
        t, v = self.window(now - 43200, now)
        r, known = ringing(t, settled(t, v)) if len(t) > 100 else None, self.store.rings(self.cfg["station"])
        old = known[-1][1] if known else None
        if len(t) > 43200 and (bool(r) != bool(old) or r and (abs(r[0] / old[0] - 1) > 0.05 or abs(np.log(r[1] / old[1])) > 0.4)):
            self.store.rings(self.cfg["station"], [now - 43200 if not known else now, r])

    def line(self, t, ln):
        m = LINE.match(ln)
        if not m or abs(int(m[1])) > 40000:
            self.bad += 1
            return
        if self.stopping:
            return
        if t < UNSET:                                        # after a power cut, until the network has set the clock
            self.last, self.value, self.state = time.time(), int(m[1]), "Waiting for the clock"
            self.count += 1
            return
        self.last, self.value, self.state, self.error = t, int(m[1]), "Recording", ""
        self.count += 1
        self.keep(self.clock.add(t, self.value))

    def keep(self, samples):
        for at, v, new in samples:
            if new:                                          # what came before is written with its own rate
                self.flush()
                self.pace = self.clock.rate
            with self.lock:
                self.seg.append((at, v))
                self.recent.append((at, v))
                while self.recent[0][0] < at - self.LIVE:
                    self.recent.popleft()
                full = len(self.seg) >= PER
            if full:
                self.flush()

    def stop(self):
        """Writes everything still in memory, because the program is about to end."""
        self.stopping = True
        time.sleep(0.05)                                     # a line being handled right now gets done
        self.keep(self.clock.finish())
        self.flush()

    def flush(self):
        with self.lock:
            self.write()

    def write(self):
        """Writes the waiting samples. Call it with the lock held."""
        try:
            while self.seg:
                part = self.seg[:PER]
                data = pack(self.cfg, self.seq, part[0][0], self.pace or self.clock.rate, [v for _, v in part])
                self.where = self.store.append(self.cfg, part[0][0], data)
                self.seg, self.seq = self.seg[PER:], self.seq + 1
        except OSError as e:                                 # keep trying, up to about an hour
            self.error = f"Cannot write: {e}"
            self.seg = self.seg[-40000:]

    def starting(self, b):
        """True while the samples before b still wait for their exact times."""
        warm = list(self.clock.warm)
        return bool(warm) and warm[0][0] - 2 <= b

    def erase(self, a, b):
        """Deletes what was recorded from a to b, on disk and in memory. Returns the number of samples."""
        with self.lock:
            self.write()
            if self.seg:
                raise OSError("the newest readings could not be written")
            gone = self.store.erase(self.cfg, a, b)
            kept = [x for x in self.recent if not a <= x[0] <= b]
            self.recent.clear()
            self.recent.extend(kept)
        return gone

    def live(self, after):
        """Samples newer than 'after', straight from memory. Arrival times stand in for sample
        times during the first seconds, while the clock is still measuring the rate."""
        with self.lock:
            new = []
            for x in reversed(self.recent):
                if x[0] <= after:
                    break
                new.append(x)
        new.reverse()
        end = new[-1][0] if new else after
        return new + [x for x in list(self.clock.warm) if x[0] > end]

    def window(self, a, b):
        """Times and values from a to b, including what is not on disk yet."""
        with self.lock:
            r, live = self.store.read(self.cfg, a, b), list(self.seg)
        t0, rate, n = unpack(r)
        i = np.arange(PER)
        t = t0[:, None] + i / np.where(rate > 0, rate, 1)[:, None]
        ok = i < n[:, None]
        t, v = t[ok], r["d"][ok].astype("f8")
        if live:
            t = np.concatenate([t, [x[0] for x in live]])
            v = np.concatenate([v, [float(x[1]) for x in live]])
        k = (t >= a) & (t <= b)
        t, v = t[k], v[k]
        if (np.diff(t) < 0).any():                           # a fraction of a second overlaps when the rate was changed
            k = np.argsort(t, kind="stable")
            t, v = t[k], v[k]
        return t, v

    def silent(self):
        """When the last reading came, or when the program started, if that is too long ago. Otherwise None."""
        since = self.last or self.born
        return since if time.time() - since > self.QUIET else None

    def status(self):
        return {"silent": self.silent(), "reopened": self.reopened, "name": self.cfg["name"], "station": self.cfg["station"], "state": self.state,
                "error": self.error, "rate": self.clock.rate, "value": self.value,
                "last": self.last, "bad_lines": self.bad, "samples": self.count}


def load_config(path):
    with open(path) as f:
        return json.load(f)
