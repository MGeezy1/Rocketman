"""Shaking that began close to our sensors: steps, doors, traffic.

Steps and doors shake at the same speeds as nearby quakes, about 0.5 to 3.5 times a second, so no filter can take them out
without taking quakes out too. What sets them apart is that the Albuquerque station, tens of kilometers away and far
quieter, does not have them. So a burst here counts as local only when its recording shows nothing at that time."""
import threading, time
import numpy as np
from signals import bandpass, settled, unring

LO, HI, STEP, HOUR = 0.5, 3.5, 2, 3600                       # frequencies, seconds of one piece
STRONG = 5                                                   # a burst is this many times the hour's usual level
THERE = 3                                                    # and Albuquerque's level this high means it was not only here
JOIN, AROUND, SIDE = 8, 30, 120                              # seconds: one burst, the time compared there, extra read at the ends


def strength(t, v, a, b):
    """How strong the shaking is against its own usual level, 10 times a second. 0 where there is no recording."""
    g = np.arange(a, b, 0.1)
    if len(t) < 600:
        return g, np.zeros(len(g))
    w = np.interp(g, t, bandpass(t, v, LO, HI))
    i = np.clip(np.searchsorted(t, g), 1, len(t) - 1)
    ok = (t[i] - t[i - 1] < 1.5) & (g >= t[0] + 5) & (g <= t[-1] - 5)   # the very ends are not reliable
    n = STEP * 10
    c = np.cumsum(np.concatenate([np.zeros(n // 2 + 1), np.where(ok, w, 0) ** 2, np.zeros(n - n // 2)]))
    e = np.sqrt(np.maximum(c[n:] - c[:-n], 0) / n)[:len(g)]
    usual = np.median(e[ok]) if ok.sum() > 3000 else 0
    return g, np.where(ok, e / usual, 0) if usual else np.zeros(len(g))


def find(own, ref, a, b):
    """[from, to] of every local burst that begins between a and b. own: the readings of our sensors, ref: Albuquerque's."""
    hit = None
    for t, v in own:
        g, s = strength(t, v, a - SIDE, b + SIDE)
        hit = s if hit is None else np.maximum(hit, s)
    if hit is None or not (hit >= STRONG).any():
        return []
    g, there = strength(*ref, a - SIDE, b + SIDE)
    on, out = g[hit >= STRONG], []
    for x, y in zip(np.r_[on[0], on[1:][np.diff(on) > JOIN]], np.r_[on[:-1][np.diff(on) > JOIN], on[-1]]):
        k = (g >= x - AROUND) & (g <= y + AROUND)
        if a <= x < b and k.any() and there[k][:-60].all() and there[k].max() < THERE:
            out.append([round(float(x) - 1, 1), round(float(y) + 1, 1)])
    return out


class Local:
    """The local bursts of any stretch. Worked out hour by hour and remembered once an hour is complete."""

    def __init__(self, sensors, ref):
        self.sensors, self.ref, self.known, self.lock = sensors, ref, {}, threading.Lock()

    def hour(self, h):
        a, b = h * HOUR, (h + 1) * HOUR
        with self.lock:
            hit = self.known.get(h)
        if hit and (hit[1] or time.time() - hit[0] < 60):
            return hit[2]
        own = []
        for s in self.sensors:
            t, v = s.window(a - SIDE, b + SIDE)
            if len(t):
                v, ring = settled(t, v), s.ring(a)
                own.append((t, unring(t, v, ring) if ring else v))
        ref = self.ref.window(a - SIDE, b + SIDE)
        out = find(own, ref, a, b)
        whole = len(ref[0]) >= (HOUR + 2 * SIDE) * 10 - 100 and time.time() > b + SIDE + 60
        with self.lock:
            self.known[h] = time.time(), whole, out
            while len(self.known) > 1500:
                self.known.pop(next(iter(self.known)))
        return out

    def between(self, a, b):
        return [x for h in range(int(a // HOUR), int(b // HOUR) + 1) for x in self.hour(h) if x[1] > a and x[0] < b]
