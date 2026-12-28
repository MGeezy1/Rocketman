#!/usr/bin/env python3
"""Listens to one sensor and reports what it sends: probe.py PORT [SECONDS] [RAWFILE]"""
import json, re, sys, time
import serial
from recorder import LINE

port, secs = sys.argv[1], float(sys.argv[2]) if len(sys.argv) > 2 else 12
raw, stamps = b"", []
with serial.Serial(port, 9600, timeout=0.5, exclusive=True) as s:
    s.reset_input_buffer()
    end = time.time() + secs
    while time.time() < end:
        c = s.read(max(1, s.in_waiting))
        raw += c
        # Count over everything so far: a read can end between the \r and \n of one line.
        stamps += [time.time()] * (len(re.findall(rb"[\r\n]+[^\r\n]", raw)) - len(stamps))
if len(sys.argv) > 3:
    with open(sys.argv[3], "wb") as f:
        f.write(raw)
lines = [x for x in re.split(rb"[\r\n]+", raw)[1:-1] if x]
good = [int(LINE.match(x)[1]) for x in lines if LINE.match(x)]
span = stamps[-1] - stamps[0] if len(stamps) > 1 else 0
print(json.dumps({"lines": len(lines), "good": len(good), "rate": round((len(stamps) - 1) / span, 1) if span else 0,
                  "min": min(good, default=None), "max": max(good, default=None),
                  "first": [x[:40].decode("ascii", "replace") for x in lines[:3]],
                  "ok": bool(len(good) > 10 and len(good) >= 0.95 * len(lines))}))
