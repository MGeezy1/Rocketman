"""The recordings of the Albuquerque Seismological Laboratory (station IU.ANMO), from NSF SAGE (EarthScope).

This is a quiet, professional station close to ours. When a quake's waves reach it is measured here, not calculated,
and the same waves are then looked for on our own sensors. Requests name that station only, never where ours is."""
import os, threading, time, urllib.parse, urllib.request
import numpy as np
from signals import bandpass

URL = "https://service.earthscope.org/fdsnws/dataselect/1/query?"
LAT, LON = 34.946, -106.457
RATE, HOUR = 10, 3600                                        # stored samples per second; one file holds an hour
KEEP = 40 * 86400
DAY = 86400                                                  # how much of our own background a match is tested against
EMPTY = np.iinfo("i4").min                                   # marks a missing sample


def steim(data, count, level):
    """The numbers in the frames of one compressed miniSEED record (Steim 1 or 2)."""
    w = np.frombuffer(data[:len(data) // 64 * 64], ">u4").reshape(-1, 16).astype("i8")
    first = int(np.int32(np.uint32(w[0, 1])))
    code = (w[:, :1] >> (30 - 2 * np.arange(16))) & 3
    code[0, 1:3] = 0                                         # the first and last value, not differences
    word, code = w.ravel(), code.ravel()
    top = word >> 30
    kinds = [(code == 1, 4, 8)]
    if level == 1:
        kinds += [(code == 2, 2, 16), (code == 3, 1, 32)]
    else:
        kinds += [((code == c) & (top == a), n, bits) for c, a, n, bits in
                  ((2, 1, 1, 30), (2, 2, 2, 15), (2, 3, 3, 10), (3, 0, 5, 6), (3, 1, 6, 5), (3, 2, 7, 4))]
    out, used = np.zeros((len(word), 7), "i8"), np.zeros(len(word), int)
    for k, n, bits in kinds:
        x = (word[k, None] >> (bits * np.arange(n - 1, -1, -1))) & ((1 << bits) - 1)
        out[k, :n] = x - ((x >> (bits - 1)) << bits)
        used[k] = n
    d = out[np.arange(7) < used[:, None]][:count]
    d[:1] = first                                            # the first difference belongs to the record before
    return np.cumsum(d)


def records(data):
    """(start, rate, values) of every record in a miniSEED file."""
    at = 0
    while at + 48 <= len(data):
        u = lambda a, n: int.from_bytes(data[at + a:at + a + n], "big")
        s = lambda a: int.from_bytes(data[at + a:at + a + 2], "big", signed=True)
        year, day, h, m, sec, frac = u(20, 2), u(22, 2), u(24, 1), u(25, 1), u(26, 1), u(28, 2)
        count, f, x, begin, block = u(30, 2), s(32), s(34), u(44, 2), u(46, 2)
        coding = size = extra = None
        while block and block + 8 <= 512:
            kind = u(block, 2)
            if kind == 1000:
                coding, size = u(block + 4, 1), 1 << u(block + 6, 1)
            elif kind == 1001:
                extra = int.from_bytes(data[at + block + 5:at + block + 6], "big", signed=True)
            step = u(block + 2, 2)
            block = step if step > block else 0
        if not size or size < 128 or at + size > len(data):
            raise ValueError("not a miniSEED file")
        rate = (f if f > 0 else -1 / f if f else 0) * (x if x > 0 else -1 / x if x else 0)
        t = (np.datetime64(f"{year:04d}-01-01") + np.timedelta64(day - 1, "D")).astype("M8[s]").astype(int) + h * 3600 + m * 60 + sec + frac / 1e4
        if not u(36, 1) & 2:                                 # the time correction is not in the start time yet
            t += int.from_bytes(data[at + 40:at + 44], "big", signed=True) / 1e4
        if count and rate > 0:
            if coding not in (3, 10, 11):
                raise ValueError(f"unknown coding {coding}")
            body = data[at + begin:at + size]
            yield t + (extra or 0) / 1e6, rate, np.frombuffer(body, ">i4", count) if coding == 3 else steim(body, count, coding - 9)
        at += size


def thin(data, a, n):
    """The recording as n values at RATE from time a on, NaN where there is none."""
    out, runs = np.full(n, np.nan), []
    for t, rate, v in sorted(records(data), key=lambda r: r[0]):
        if runs and abs(runs[-1][0] + sum(map(len, runs[-1][2])) / rate - t) < 0.5 / rate and runs[-1][1] == rate:
            runs[-1][2].append(v)
        else:
            runs.append((t, rate, [v]))
    for t, rate, v in runs:
        v = np.concatenate(v).astype(float)
        if len(v) < 10 * rate:
            continue
        # Everything above what RATE can hold is taken out first. The ends are mirrored, so they do not swing.
        pad = min(len(v) - 1, int(20 * rate))
        x = np.concatenate([2 * v[0] - v[pad:0:-1], v, 2 * v[-1] - v[-2:-pad - 2:-1]])
        f = np.fft.rfftfreq(len(x), 1 / rate)
        x = np.fft.irfft(np.fft.rfft(x) / np.sqrt(1 + (f / (0.4 * RATE)) ** 16), len(x))[pad:pad + len(v)]
        i = np.arange(max(0, int(np.ceil((t - a) * RATE))), min(n, int((t + (len(v) - 1) / rate - a) * RATE) + 1))
        out[i] = np.interp(a + i / RATE, t + np.arange(len(v)) / rate, x)
    return out


class Station:
    """Reads like one of our sensors: window(a, b). What is missing is fetched once and kept."""
    cfg = {"name": "Albuquerque", "station": "ANMO"}

    def __init__(self, folder):
        self.folder = os.path.join(folder, "albuquerque")
        self.lock, self.asked, self.busy, self.error = threading.Lock(), {}, set(), ""

    def fetch(self, a, b):
        stamp = lambda t: time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t))
        q = {"net": "IU", "sta": "ANMO", "loc": "00", "cha": "BHZ", "start": stamp(a), "end": stamp(b)}
        with urllib.request.urlopen(URL + urllib.parse.urlencode(q), timeout=60) as r:
            return r.read() if r.status == 200 else b""      # 204: nothing recorded then

    def path(self, h):
        return os.path.join(self.folder, f"{h}.npy")

    def stored(self, h):
        try:
            x = np.load(self.path(h))
            return np.where(x == EMPTY, np.nan, x) if len(x) == HOUR * RATE else None
        except (OSError, ValueError, EOFError):
            return None

    def lacks(self, a, b):
        """The hours of a stretch that are not all here yet and may be asked for again now."""
        now, out = time.time(), []
        for h in range(int(a // HOUR), int((b - 1e-6) // HOUR) + 1):
            if h * HOUR > now - 100 or h * HOUR < now - KEEP:
                continue
            x = self.stored(h)
            want = min(HOUR, now - 90 - h * HOUR, b - h * HOUR) * RATE
            have = 0 if x is None or np.isnan(x).all() else int(np.nonzero(~np.isnan(x))[0][-1]) + 1
            hole = have < want - 5 * RATE
            last, tries = self.asked.get(h, (0, 0))
            if hole and now - last > min(6 * 3600, 60 * 2 ** max(0, tries - 3)):
                out.append(h)
        return out

    def load(self, a, b):
        """Fetches what is missing. True when the stretch is as complete as it can be now."""
        for h in self.lacks(a, b):
            with self.lock:
                if h in self.busy:
                    continue
                self.busy.add(h)
            try:
                last, tries = self.asked.get(h, (0, 0))
                self.asked[h] = time.time(), tries + (time.time() > (h + 1) * HOUR + 900)
                old, p = self.stored(h), 0                   # only what is new is asked for, with some overlap
                if old is not None and not np.isnan(old).all():
                    gap = np.isnan(old)
                    p = max(0, (int(np.argmax(gap)) if gap.any() else len(old)) - 5 * RATE)
                x = thin(self.fetch(h * HOUR + p / RATE - 30, (h + 1) * HOUR + 30), h * HOUR, HOUR * RATE)
                if p:
                    x[:p] = old[:p]
                    x = np.where(np.isnan(x), old, x)
                if not np.isnan(x).all():
                    os.makedirs(self.folder, exist_ok=True)
                    new = f"{self.path(h)}.{threading.get_ident()}.new"
                    with open(new, "wb") as f:
                        np.save(f, np.where(np.isnan(x), EMPTY, np.round(x)).astype("i4"))
                    os.replace(new, self.path(h))
                self.error = ""
            except Exception as e:
                self.error = f"Albuquerque's recording could not be fetched: {e}"
                return False
            finally:
                self.busy.discard(h)
        return not self.lacks(a, b)

    def ask(self, a, b):
        """Like load, without waiting for it. True while something is on its way."""
        if self.busy:
            return True
        if not self.lacks(a, b):
            return False
        threading.Thread(target=self.load, args=(a, b), daemon=True).start()
        return True

    def window(self, a, b):
        t, v = [np.zeros(0)], [np.zeros(0)]
        for h in range(int(a // HOUR), int(b // HOUR) + 1):
            x = self.stored(h)
            if x is not None:
                s = h * HOUR + np.arange(len(x)) / RATE
                k = (s >= a) & (s <= b) & ~np.isnan(x)
                t.append(s[k])
                v.append(x[k])
        return np.concatenate(t), np.concatenate(v)

    def prune(self):
        try:
            for f in os.listdir(self.folder):
                if f.split(".")[0].isdigit() and int(f.split(".")[0]) * HOUR < time.time() - KEEP or f.endswith(".new"):
                    os.remove(os.path.join(self.folder, f))
        except OSError:
            pass


def level(w, step, rate=RATE):
    """How strong the shaking is around every sample, over step seconds."""
    n = max(1, int(step * rate))
    c = np.cumsum(np.concatenate([np.zeros(n // 2 + 1), w * w, np.zeros(n - n // 2)]))
    return np.sqrt(np.maximum(c[n:] - c[:-n], 0) / n)[:len(w)]


def even(t, v, grid, lo, hi):
    """The filtered recording at evenly spaced times, 0 where there is none, and where there is some."""
    w = np.interp(grid, t, bandpass(t, v, lo, hi))
    i = np.clip(np.searchsorted(t, grid), 1, len(t) - 1)
    ok = (t[i] - t[i - 1] < 1.5) & (grid >= t[0]) & (grid <= t[-1])
    return np.where(ok, w, 0), ok


def turned(w):
    """The wave together with itself a quarter turn later, so a sensor that delays or flips it a little still matches."""
    f = np.fft.fft(w)
    n = len(w)
    f[1:(n + 1) // 2] *= 2
    f[n // 2 + 1:] = 0
    return np.fft.ifft(f)


def alike(x, y, ok):
    """How well shape x fits at every place in y: 1 is the same shape at any strength."""
    n, size = len(x), 1 << (len(y) + len(x)).bit_length()
    c = np.fft.ifft(np.fft.fft(y, size) * np.conj(np.fft.fft(x, size)))[:len(y) - n + 1]
    run = lambda z: (lambda s: s[n:] - s[:-n])(np.cumsum(np.concatenate([[0.0], z])))
    power, whole = run(np.abs(y) ** 2), run(ok.astype(float)) > 0.98 * n
    return np.where(whole & (power > 1e-9 * power.max()), np.abs(c) / np.sqrt(np.maximum(power, 1e-30) * np.sum(np.abs(x) ** 2)), 0)


# name, frequencies, seconds of one piece, length of the shape, seconds it may be off here
FAR = [("P wave", 0.5, 2.0, 3, 30, 2.5), ("surface waves", 0.03, 0.1, 20, 400, 15)]
TEST = [("P wave", 1.0, 3.0, 2, 20, 2.5)]                    # a nuclear test is a short, quick knock
NEAR = [("main shaking", 1.0, 3.0, 3, None, 5)]


# Before saying "Albuquerque recorded it" more is asked for the slower and longer waves, because at a random moment they reach
# 3 times the background more often. Chosen on one week, where the accidents were then 1 to 5 in 100. In four other weeks they
# were 2 in 100 for first waves, 5 for main shaking and 10 for surface waves, which last long and often come from other quakes.
CLEAR = {"P wave": 3, "surface waves": 4, "main shaking": 4}


def span(q, arrive, wave):
    """The time in which a wave is looked for at the Albuquerque station."""
    km, first = float(q["km"]), arrive["P"] or arrive["surface"]
    if wave == "surface waves":
        return q["time"] + km / 4.6, q["time"] + km / 2.8 + 120
    return first - 10, first + (60 if km > 1500 else km / 2.5 - (first - q["time"]) + 40)


def at_station(q, arrive, t, v):
    """The waves of a quake that the Albuquerque station recorded: when they began, when they were strongest, how strong."""
    out = []
    far = float(q["km"]) > 1500
    for wave, lo, hi, step, length, slack in (TEST + FAR[1:] if q.get("nuclear") else FAR) if far else NEAR:
        a, b = span(q, arrive, wave)
        start = (arrive["P"] or arrive["surface"]) - 30
        k0 = max(t[0], start - 3600) if len(t) else 0
        if len(t) < 1000 or t[-1] < b - 5 or start - k0 < 600:
            continue
        g = np.arange(k0, min(t[-1], b + 60), 1 / RATE)
        w, ok = even(t, v, g, lo, hi)
        e, quiet, k = level(w, step), (g < start) & ok, (g >= a) & (g <= b) & ok
        if quiet.sum() < 600 * RATE or k.sum() < 10 * RATE:
            continue
        usual, n = np.median(e[quiet]), int(min(k.sum(), quiet.sum() // 6))
        bumps = [x.max() for x in np.array_split(e[quiet], max(6, quiet.sum() // n))]
        i = int(np.argmax(np.where(k, e, 0)))
        ratio = float(e[i] / max(usual, 1e-9))
        need = max(3.0, 1.2 * float(np.percentile(bumps, 90)) / max(usual, 1e-9))
        m = {"wave": wave, "ratio": round(ratio, 1), "need": round(need, 1), "usual": float(usual)}
        # A nuclear test is compared with our sensors even when Albuquerque hardly noticed it. That costs nothing in false
        # alarms, because the comparison is judged against our own background.
        m["seen"] = bool(ratio >= (2 if q.get("nuclear") else need))
        m["clear"] = bool(ratio >= max(need, CLEAR[wave]))
        if m["seen"]:
            # It began where the shaking last rose out of the background without falling back into it for long.
            need = min(need, ratio)
            weak = 0.8 * need * usual if not length else max(0.8 * need * usual, 0.15 * e[i])
            on = np.flatnonzero(k & (e >= min(weak, e[i])) & (np.arange(len(e)) <= i))
            gap = np.flatnonzero(np.diff(on) > (5 if length == 30 or length == 20 else 60) * RATE)
            m.update(at=round(float(g[on[gap[-1] + 1] if len(gap) else on[0]]) + (step / 2 if wave != "surface waves" else 0), 1), top=round(float(g[i]), 1))
        out.append(m)
    return out


def sums(z, n):
    c = np.cumsum(np.concatenate([[0.0], z]))
    return c[n:] - c[:-n]


def same_waves(q, there, here, m, ref, own):
    """Compares a wave that Albuquerque recorded with one of our sensors, at the moment it was due and at all others before.

    This is waveform correlation, also called matched filtering (Gibbons and Ringdal 2006). A distant quake shakes both
    places the same way, so its shape there is looked for here. The shape of a near quake changes on the way, but the
    shaking still grows and fades alike, so that is compared instead. fit is the correlation, 1 for the same shape.
    alike says in how many equally long stretches of the day before, when these waves cannot have been here, our own
    background fit at least as well. That measures the chance of an accident instead of assuming one."""
    wave = m["wave"]
    lo, hi, step, length, slack = next(x[1:] for x in (TEST + FAR if q.get("nuclear") else FAR + NEAR) if x[0] == wave)
    rate = 1 if wave == "surface waves" else RATE            # slow waves need fewer samples
    key = "surface" if wave == "surface waves" else "P"
    shift = (here[key] or here["surface"]) - (there[key] or there["surface"])
    a, b = span(q, there, wave)
    (t, v), (tn, vn) = ref, own
    if len(tn) < 1000 or tn[-1] < b + shift - 5:
        return None
    if wave == "surface waves":
        p0, p1 = max(a, m["top"] - length / 2), min(b + 60, m["top"] + length / 2)
    elif length:
        p0, p1 = m["at"] - 3, m["at"] + length
    else:
        p0, p1 = m["at"] - 15, min(b, m["top"] + 30)
    k = (t > p0 - 900) & (t < p1 + 900)
    x, _ = even(t[k], v[k], np.arange(p0, p1, 1 / rate), lo, hi)
    g = np.arange(tn[0], min(tn[-1], p1 + shift + slack + 5), 1 / rate)
    n = len(x)
    if len(g) < 2 * n:
        return None
    y, ok = even(tn, vn, g, lo, hi)
    if length:
        fit = alike(turned(x), turned(y), ok)
    else:
        ex = np.log(np.maximum(level(x, step) / m["usual"], 1))
        e = level(y, step)
        if not e.any():
            return None
        ey, zx = np.log(np.maximum(e / np.median(e[e > 0]), 1)), ex - ex.mean()
        size = 1 << (len(ey) + n).bit_length()
        c = np.fft.irfft(np.fft.rfft(ey, size) * np.conj(np.fft.rfft(zx, size)), size)[:len(ey) - n + 1]
        var = sums(ey ** 2, n) - sums(ey, n) ** 2 / n
        fit = np.where((var > 1e-6 * n) & (sums(ok.astype(float), n) > 0.98 * n), c / np.sqrt(np.maximum(var, 1e-12) * np.sum(zx ** 2)), 0)
    at, s = int(round((p0 + shift - g[0]) * rate)), int(slack * rate)
    if at - s < 0 or at + s >= len(fit) or fit[at - s:at + s + 1].max() <= 0:
        return None
    i = at - s + int(np.argmax(fit[at - s:at + s + 1]))
    w = 2 * s + 1                                            # every stretch gets as many tries as the real moment had
    stop = int(((here["P"] or here["surface"]) - 30 - g[0]) * rate) - n
    count = min(DAY * rate, max(0, stop)) // w
    old = fit[stop - count * w:stop].reshape(count, w).max(1) if count else np.zeros(0)
    old = old[old > 0]
    power = np.concatenate([[0.0], np.cumsum(y * y)])        # how loud it was here then, compared with an ordinary moment
    loud = np.sqrt((power[n:] - power[:-n]) / n)[:len(fit)]
    usual = np.median(loud[max(0, stop - DAY * rate):max(1, stop)][::n])
    lag = (i - at) / rate
    return {"wave": wave, "fit": round(float(fit[i]), 2), "alike": [int(np.sum(old >= fit[i])), len(old)], "late": round(lag, 1),
            "loud": round(float(loud[i] / max(usual, 1e-9)), 1), "at": round(m["at"] + shift + lag, 1), "top": round(m["top"] + shift + lag, 1)}


# The one limit: 1 false detection in 200 quakes compared. Measured with another station (GS.NM01) in our
# place, on four weeks that nothing was chosen on: 1 in 170 of 68,148 random moments, and 106 real quakes found of the 220 that
# Albuquerque recorded clearly, plus 6 it recorded weakly. On our own recordings: 3 of 1,176 random moments.
LIMIT = 0.005


NOISY = 3                                                    # this much louder than usual here is too noisy to tell


def verdict(tests):
    """(chance, whether it counts as detected, whether there was enough recording to tell).

    The chance that our background alone would have fit this well: (1 + as good) / (1 + all) for one comparison (Phipson
    and Smyth 2010), times the number of comparisons made for this quake (Bonferroni), because each one is another try."""
    if not tests:
        return None, False, False
    chance = min(1.0, len(tests) * min((1 + m["alike"][0]) / (1 + m["alike"][1]) for m in tests))
    return float(f"{chance:.2g}"), chance <= LIMIT, len(tests) / (1 + max(m["alike"][1] for m in tests)) <= LIMIT
