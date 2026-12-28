# The hardware

What this seismograph runs on. To connect something different, see the [instruction manual](MANUAL.md#1-will-my-equipment-work).

## Overview

```
 long pendulum ──coil──► Infiltec QM-1.0 ──serial──► USB adapter ─┐
                                                                  ├─► Raspberry Pi 4B ──► home screen
 small sensor ───coil──► Infiltec QM-1.0 ──serial──► USB adapter ─┘          │
                                                                             ▼
                                                             second Pi (3B) ──► public website
```

| Part | What we use |
|---|---|
| Horizontal sensor | Home-built long pendulum |
| Vertical sensor | Home-built, smaller, with a short weighted arm |
| Electronics | Two [Infiltec QM-1.0](https://www.infiltec.com/seismo/inf-qm10.htm) boards, one for each sensor |
| Connection | A USB serial adapter for each board |
| Recorder | Raspberry Pi 4B, 4 GB, Ubuntu Server 26.04 |
| Website | Raspberry Pi 3B (optional) |
| Storage | The SD card. A USB drive can be added at any time |

## The sensors

**Horizontal.** A long boom with a weight swings sideways, like a gate, in the style of the well-known Lehman seismometer. When the ground moves, the weight tends to stay where it is. A magnet and a coil turn the difference into a small voltage. A paddle in a tub of oil and STP oil treatment slows the swing, so that one push doesn't keep it moving.

**Vertical.** A smaller sensor for up-and-down motion. It has very little damping, so it rings on its own note, about 0.6 times a second, after every push. The program measures that note by itself, and the filter "Ringing removed" takes it out of the picture. The recording itself is never changed.

**Damping matters.** Oil gets thicker in the cold, which changes the damping with the seasons. A copper or aluminum plate moving between strong magnets is the usual alternative. We haven't tried it yet.

## The electronics

The QM-1.0 amplifies the coil's voltage, filters it, and sends it as numbers over a serial cable. The serial port also powers it.

| | |
|---|---|
| Serial format | 9600 baud, 8 data bits, no parity, 1 stop bit |
| Each reading | A whole number from -32767 to +32767, as text on its own line |
| Designed for | A pickup coil of about 9,000 ohms (Infiltec) |

Switches 3 to 6 on the board set how many readings it sends each second. Only one of them may be on. Switches 1 and 2 are for testing and stay off.

| Switch on | Infiltec's page says | We measured |
|---|---|---|
| 3 | 34 a second | not tried |
| **4 (ours)** | 18 a second | **21.3 a second**, on both boards |
| 5 | 12 a second | not tried |
| 6 | 8 a second, the QM-1.0's default | not tried |

You don't have to tell the program the rate. It measures it, and it follows when you change the switch.

**What it can see.** In our recordings, the boards weaken shaking faster than about once a second. That suits distant quakes, whose waves are slow. Small quakes nearby shake faster, so they come through weaker. A higher sample rate doesn't change that.

## What we learned

- **Keep each sensor in its own USB socket.** The program tells the sensors apart by the socket.
- **A USB adapter can fall silent after a restart.** It happened to us once, and unplugging it and plugging it back in fixed it. The program now warns you and tries to reopen the connection.
- **The readings are not calibrated.** They are the board's own counts, not a speed in meters a second.

Building instructions and background: [Infiltec's seismology page](https://www.infiltec.com/seismo/).
