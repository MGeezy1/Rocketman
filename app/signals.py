"""Filters, screen-sized summaries and spectrograms."""
import base64
import numpy as np


def pieces(t):
    """Index ranges without gaps. A step is a gap when it is much longer than the steps around it, so recordings
    from before and after a change of the sample rate both stay whole."""
    if len(t) < 2:
        return [(0, len(t))]
    d = np.diff(t)
    near = np.minimum(np.append(d[1:], d[-1]), np.append(d[0], d[:-1])) if len(d) > 2 else np.median(d)
    cut = np.flatnonzero((d > 3 * np.median(d)) & (d > 3 * near)) + 1
    e = [0, *cut.tolist(), len(t)]
    return list(zip(e, e[1:]))


def uniform(t, v):
    """The same recording at one sample rate, the slowest in it, for what needs equal steps. Unchanged when the rate
    never changed."""
    runs = [(a, b, (t[b - 1] - t[a]) / (b - a - 1)) for a, b in pieces(t) if b - a >= 64]
    if not runs or max(r[2] for r in runs) < 1.2 * min(r[2] for r in runs):
        return t, v
    step, T, V = max(r[2] for r in runs), [], []
    for a, b, d in runs:
        if step > 1.2 * d:
            x = np.arange(t[a], t[b - 1], step)
            T.append(x)
            V.append(np.interp(x, t[a:b], bandpass(t[a:b], v[a:b], None, 0.4 / step) + np.linspace(v[a:a + 8].mean(), v[b - 8:b].mean(), b - a)))
        else:
            T.append(t[a:b])
            V.append(v[a:b])
    return np.concatenate(T), np.concatenate(V)


def peak(t, v, a, settle=20):
    """The largest value from time a on, and the time from which values count.

    The swing while a sensor settles, for 20 s after a restart, is left out."""
    ok, steady = np.ones(len(t), bool), a
    for i in np.flatnonzero(np.diff(t, prepend=a) > 1.5):
        steady = float(t[i]) + settle
        ok[i:np.searchsorted(t, steady)] = False
    return float(np.abs(v[ok] if ok.any() else v).max()), steady


def bandpass(t, v, lo, hi):
    """Zero-phase filter with smooth edges. lo or hi may be None."""
    out = np.zeros(len(v))
    for a, b in pieces(t):
        n = b - a
        if n < 16:
            continue
        x = v[a:b] - np.linspace(v[a:a + 8].mean(), v[b - 8:b].mean(), n)
        pad = min(n - 1, max(2000, int(230 * (n - 1) / (t[b - 1] - t[a]))))
        x = np.concatenate([-x[pad:0:-1], x, -x[-2:-pad - 2:-1]])
        size = 1 << (len(x) - 1).bit_length()
        f = np.fft.rfftfreq(size, (t[b - 1] - t[a]) / (n - 1))
        g = np.ones(len(f))
        with np.errstate(divide="ignore"):
            if lo:
                g /= np.sqrt(1 + (lo / np.maximum(f, 1e-9)) ** 8)
            if hi:
                g /= np.sqrt(1 + (f / hi) ** 8)
        out[a:b] = np.fft.irfft(np.fft.rfft(x, size) * g, size)[pad:pad + n]
    return out


def envelope(t, v, a, b, bins):
    """Lowest and highest value in each screen column; None where there is no data."""
    lo, hi = np.full(bins, np.inf), np.full(bins, -np.inf)
    i = np.clip(((t - a) / (b - a) * bins).astype(int), 0, bins - 1)
    np.minimum.at(lo, i, v)
    np.maximum.at(hi, i, v)
    f = lambda x: [round(float(y), 1) if np.isfinite(y) else None for y in x]
    return f(lo), f(hi)


def spectrogram(t, v, a, b, cols=300, rows=48, fmin=0.02, fine=False):
    """Loudness (0-255) by time and frequency, low frequencies in row 0. fine: more detail, sent as base64."""
    if fine:
        cols, rows = 800, 96
    t, v = uniform(t, v)
    if len(t) < 64:
        return None
    dt = float(np.median(np.diff(t)))
    n = 1 << max(6, min(10, int(np.log2(max(64, (b - a) / dt / 12)))))
    size = 2 * n if fine else n
    win = np.hanning(n)
    f = np.fft.rfftfreq(size, dt)
    fmin = max(fmin, 1 / (n * dt))
    edges = np.geomspace(fmin, f[-1], rows + 1)
    pick = np.clip(np.searchsorted(f, np.sqrt(edges[1:] * edges[:-1])), 1, len(f) - 1)
    out = np.full((rows, cols), np.nan)
    at = a + (np.arange(cols) + .5) / cols * (b - a)
    if len(t) < n:
        return None
    # Each column is measured over n samples around it. Next to a gap they are taken from its own side only,
    # so a short stop of the recorder leaves a blank as short as the stop itself.
    i = np.minimum(np.maximum(0, np.searchsorted(t, at) - n // 2), len(t) - n)
    for p, q in pieces(t):
        if q - p >= n:
            own = (t[p] - dt <= at) & (at <= t[q - 1] + dt)
            i[own] = np.clip(i[own], p, q - n)
    ok = (t[i + n - 1] - t[i] <= 1.05 * n * dt) & (t[i] - dt <= at) & (at <= t[i + n - 1] + dt)
    if not ok.any():
        return None
    x = v[i[ok][:, None] + np.arange(n)]
    out[:, ok] = 20 * np.log10(np.abs(np.fft.rfft((x - x.mean(axis=1, keepdims=True)) * win, size))[:, pick] + 1e-3).T
    p, q = np.nanpercentile(out, [10, 99.7])
    z = np.clip((out - p) / max(q - p, 12) * 254 + 1, 1, 255)
    z = np.nan_to_num(z, nan=0).astype("u1").ravel()
    return {"rows": rows, "cols": cols, "fmin": float(edges[0]), "fmax": float(edges[-1]),
            "z": base64.b64encode(z.tobytes()).decode() if fine else z.tolist()}


def ringing(t, v, lo=0.35, hi=1.1, secs=117.5):
    """The note a sensor rings on after every bump, as (frequency, damping), or None if it does not ring.

    A pendulum or spring with little damping makes a sharp peak in the everyday background. The shape of that peak is
    fitted, so nothing has to be known about the sensor, and damping added later is noticed."""
    t, v = uniform(t, v)
    if len(t) < 64:
        return None
    n = int(round(secs / float(np.median(np.diff(t)))))      # long enough to see how sharp the note is, at any sample rate
    win, all_ = np.hanning(n), []
    for a, b in pieces(t):
        for i in range(a, b - n + 1, n // 2):
            x = v[i:i + n]
            all_.append(np.abs(np.fft.rfft((x - x.mean()) * win)) ** 2)
    if len(all_) < 40:                                       # about 40 minutes
        return None
    f = np.fft.rfftfreq(n, float(np.median(np.diff(t))))
    k = (f >= lo) & (f <= hi)
    f, p = f[k], np.log(np.median(all_, 0)[k] + 1e-9)
    base = np.stack([np.ones(len(f)), np.log(f), np.log(f) ** 2], 1)

    def misfit(f0=None, z=None):
        y = p if f0 is None else p + np.log((1 - (f / f0) ** 2) ** 2 + (2 * z * f / f0) ** 2)
        return float(np.sum((y - base @ np.linalg.lstsq(base, y, rcond=None)[0]) ** 2))

    grid = [(misfit(x, z), x, z) for x in np.arange(lo + 0.05, hi - 0.05, 0.004) for z in np.geomspace(0.008, 0.3, 20)]
    e, f0, z = min(grid)
    e, f0, z = min((misfit(x, y), x, y) for x in f0 + np.arange(-4, 5) * 0.001 for y in z * np.geomspace(0.85, 1.18, 9))
    return (round(float(f0), 4), round(float(z), 4)) if e < 0.25 * misfit() and z < 0.15 else None


def unring(t, v, ring, z=0.7):
    """The readings as a well damped sensor would have given them. Bumps last as long as they really did."""
    out, (f0, z0) = np.array(v, "f8"), ring
    for a, b in pieces(t):
        if b - a < 16:
            continue
        x, pad = v[a:b] - np.median(v[a:b]), max(2000, int(230 * (b - a - 1) / (t[b - 1] - t[a])))
        size = 1 << (b - a + pad).bit_length()
        w = np.fft.rfftfreq(size, (t[b - 1] - t[a]) / (b - a - 1)) / f0
        out[a:b] = np.fft.irfft(np.fft.rfft(x, size) * (1 - w ** 2 + 2j * z0 * w) / (1 - w ** 2 + 2j * z * w), size)[:b - a]
    return out


def settled(t, v, after=1.5, secs=3):
    """The big swing in the first seconds after a sensor starts is not the ground: it is replaced by the level that follows."""
    out = np.array(v, "f8")
    for a, b in pieces(t):
        if (a or b - a > 200) and b - a > 60 and (a == 0 or t[a] - t[a - 1] > after):
            k = a + int(np.searchsorted(t[a:b], t[a] + secs))
            level = np.median(out[k:min(b, k + 300)]) if k < b else 0
            if np.abs(out[a:k] - level).max(initial=0) > 20 * np.median(np.abs(out[k:min(b, k + 300)] - level)) + 50:
                out[a:k] = level
    return out
