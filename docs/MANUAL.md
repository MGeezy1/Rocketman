# Instruction manual

For anyone who wants to run Rocketman with their own seismometers.

**The short version:**

1. Check that your sensors send [what the program needs](#1-will-my-equipment-work).
2. [Put Ubuntu on the Pi and install the program](#3-install-it-on-the-pi).
3. [Connect the two sensors](#4-connect-your-sensors), one at a time, when it asks.
4. Open the address it shows, on any computer at home.

**Contents**

1. [Will my equipment work?](#1-will-my-equipment-work)
2. [Try it first](#2-try-it-first)
3. [Install it on the Pi](#3-install-it-on-the-pi)
4. [Connect your sensors](#4-connect-your-sensors)
5. [Use the screen](#5-use-the-screen)
6. [Your recordings](#6-your-recordings)
7. [Website and phone alerts](#7-website-and-phone-alerts)
8. [If you are not near Albuquerque](#8-if-you-are-not-near-albuquerque)
9. [When something is wrong](#9-when-something-is-wrong)

## 1. Will my equipment work?

The program doesn't care which sensor you have. It cares about what arrives on the USB port.

**It needs:**

- **Two sensors**, one vertical and one horizontal, each on its own USB serial port. The setup asks for both.
- **One whole number per line**, as plain text, such as `-117` or `+00042`. Each line ends with a carriage return, a line feed or both.
- **9600 baud**, 8 data bits, no parity, 1 stop bit.
- **Values between -40000 and 40000**, with zero meaning no movement. Anything outside is thrown away.
- **A steady rate.** We suggest 8 to 34 readings a second. You don't have to tell the program which.

**It doesn't accept** decimals, two numbers on a line, or any text next to the number.

### What has been tried

| Equipment | State |
|---|---|
| Two Infiltec QM-1.0 boards on USB serial adapters, Raspberry Pi 4B, Ubuntu Server 26.04 | **In daily use**, at about 8.7 and 21.3 readings a second |
| Raspberry Pi 3B as the website Pi | **In daily use** |
| Rates from 8.7 to 33.5 a second | Tested with simulated data |
| Lines ending in carriage return, line feed or both | Tested with simulated data |
| Other Infiltec boards, such as the QM-4.5 | Not tried. Infiltec describes the same number format |
| Arduino or another microcontroller | Not tried |
| Only one sensor | Not tried, and the setup asks for two |
| Sensors that send another format, such as the AS-1 or Raspberry Shake | Not supported |
| Other Pi models or other versions of Linux | Not tried |

If you get something else working, please [open an issue](https://github.com/MGeezy1/Rocketman/issues) and tell us.

### RS-232 or logic level?

Boards such as the QM-1.0 have a 9-pin RS-232 plug and need a **USB to RS-232 adapter**. Bare microcontroller pins use 3.3 or 5 volts and need a **USB to TTL adapter**, or the board's own USB port. Don't mix them up: RS-232 voltages can destroy a microcontroller or a Pi.

### Sending readings from a microcontroller

This small Arduino sketch shows the format. We haven't tried it with a real sensor.

```cpp
const int EVERY = 50;                 // milliseconds between readings: 20 a second
unsigned long next = 0;

void setup() { Serial.begin(9600); }

void loop() {
  if ((long)(millis() - next) >= 0) {
    next += EVERY;
    Serial.println(analogRead(A0) - 512);   // zero in the middle
  }
}
```

An Arduino Uno's own converter has only 1,024 steps, which is too coarse for faint quakes. Use an amplifier and a 16-bit converter for real recordings. Filter out everything faster than half your sample rate before the converter, or it will show up as false slow shaking.

## 2. Try it first

You can see everything without a Pi or sensors, on a Linux computer with Python 3 and git:

```
git clone https://github.com/MGeezy1/Rocketman
cd Rocketman
python3 -m venv .venv
. .venv/bin/activate
pip install numpy pyserial cryptography
python3 app/demo.py
```

Open http://localhost:8080 for the home screen and http://localhost:8082 for the website. The data is simulated. Press Ctrl+C to stop it. If the second command fails on Ubuntu, run `sudo apt install python3-venv` first.

## 3. Install it on the Pi

**You need:** a Raspberry Pi 4B with 4 GB of memory, its power supply, an SD card, a computer with a card reader, and internet for the Pi. The Pi doesn't need a screen or keyboard.

**Prepare the card**

1. On your computer, install [Raspberry Pi Imager](https://www.raspberrypi.com/software/) and put in the SD card. Everything on that card will be erased.
2. Choose your Pi model, then **Ubuntu Server 26.04 LTS (64-bit)**, listed with the other general-purpose systems. Check the number, because newer versions are listed there too.
3. In the settings, choose a name for the Pi, such as `seismo`, a user name and password, and your Wi-Fi. Turn on SSH.
4. Write the card, put it in the Pi and connect the power. The first start takes a few minutes.

Ubuntu's own [step-by-step guide](https://ubuntu.com/tutorials/how-to-install-ubuntu-on-your-raspberry-pi) has pictures.

**Log in** from a terminal on your computer, with the names you chose:

```
ssh YOUR-USER-NAME@seismo.local
```

If that name isn't found, use the Pi's address from your router's device list instead of `seismo.local`.

**Install the program** on the Pi:

```
git clone https://github.com/MGeezy1/Rocketman
cd Rocketman
sudo bash seismo-setup.sh
```

This installs the program, sets the clock from the NIST time server, and makes recording start by itself after a power cut. It doesn't format any drive. At the end it says "Next: sudo seismo sensors". If the Pi says git isn't found, run `sudo apt install git` first.

**To update later:** run `git pull` in that folder, then `sudo bash seismo-setup.sh` again. Settings and recordings are kept.

## 4. Connect your sensors

```
sudo seismo sensors
```

1. Unplug both sensors when it asks, and press Enter.
2. Plug in the **horizontal** one and press Enter. The program listens for 15 seconds.
3. Plug in the **vertical** one and press Enter. It listens again.
4. Type your latitude, longitude and a place name. If you press Enter at the position, you get the center of Albuquerque, so type your own. The position is used to work out when a quake's waves reach you, and it stays on the Pi.

For each sensor you see a line like this one:

```
{"lines": 169, "good": 169, "rate": 21.3, "min": -449, "max": 440, "first": ["-00117", "-00080", "-00043"], "ok": true}
```

`rate` is the readings a second. `ok` is true when at least 95 of 100 lines are readable. If it is false, `first` shows what your sensor really sends.

Then let the other computers at home open the screen:

```
sudo seismo screen home
```

It shows the address to open. **There is no password:** anyone on your home network can look, save and delete.

**After this, keep each sensor in the same USB socket.** If vertical and horizontal are the wrong way around, run `sudo seismo flip`.

**Check that everything is healthy:**

```
seismo check
```

Every line should start with OK. The clock and the world list can need a few minutes.

**Check that it reacts.** Open the screen, choose 2 min, and walk past the sensors. You should see it within a second or so.

## 5. Use the screen

![The home screen with simulated data](traces.png)

**Three views:** Traces shows both sensors live. Paper drum shows up to a whole day on one sheet. Map shows the world's quakes.

| Control | What it does |
|---|---|
| Earlier, Later, Live | Moves through time. Live returns to now |
| Gain − / Auto / + | Makes the waves smaller or larger, separately for each sensor. It never changes the recording |
| Filter: Ringing removed | Takes out a sensor's own note, if it has one |
| Filter: Nearby quakes | Shows faster shaking, 0.5 to 3 times a second |
| Filter: Distant quakes | Shows slow waves, 10 to 30 seconds long |
| Albuquerque | Adds the recording of a professional station, for comparison |
| Dim local noise | Fades steps, doors and traffic |
| Save this | Keeps the part you selected by dragging, or the stretch you see. On Live, that is the last 10 minutes at most |

**The bands under each trace** show how fast the ground shakes, slow at the bottom and fast at the top. Brighter means stronger.

### Save something you want to keep

1. Drag across the trace to choose the part you want.
2. Press **Save this**, give it a name and press **Save**.
3. Find it again on the **Saved** tab. **Write-up** lets you describe what happened, and **Show on the website** makes it public.

### Look up an earthquake

**World events** lists quakes of magnitude 4.5 and up, smaller ones within 1,000 km of you, and nuclear tests. Click one to see its details and why it was detected or not. A result takes a while, because the waves have to arrive and the comparison needs the professional station's recording. How it decides is explained [on the front page](../README.md#how-a-detection-is-decided).

**Give it a day.** Each quake is compared with the day before it, so a new installation can't judge the first ones properly.

## 6. Your recordings

- **Where:** `/var/lib/seismograph` on the SD card. After `sudo seismo drive`, they go to `/srv/seismo/recordings` on the USB drive. The drive must already be formatted as ext4 or exFAT.
- **Format:** miniSEED, one file for each sensor and day. Seismology software such as ObsPy can read them.
- **Saved events** are separate copies, in a folder called `saved`.
- **Units:** the numbers your electronics sent. They are not calibrated.
- **Old recordings are kept** until the disk is full. To delete them automatically, set `"days_to_keep"` in `/etc/seismo.json` to a number of days and run `sudo systemctl restart seismograph`. Saved events stay.
- **Backups:** there are none. Copy what matters to another computer.

## 7. Website and phone alerts

Both are optional. The website needs a domain name of your own.

1. Do the changes in the table below first, on both Pis.
2. On the recorder, run `sudo seismo publish WEBSITE-PI-ADDRESS`.
3. On the second Pi, get the program with `git clone` as in part 3, then run `sudo bash seismo-setup.sh website RECORDER-ADDRESS`.
4. Connect port 8081 of the website Pi to your domain. For a domain on Cloudflare, install `cloudflared`, then run `sudo bash tunnel-setup.sh RECORDER-ADDRESS YOUR-WEB-ADDRESS`.

With only one Pi, run `sudo seismo publish` instead of steps 2 and 3. Connect your domain to port 8081 yourself, because `tunnel-setup.sh` is only for a separate website Pi.

Only ever put port **8081** on the internet. Port 8080 is your private screen.

**Replace our names with yours**, then run `sudo bash seismo-setup.sh` again on the recorder:

| File | What to change |
|---|---|
| `app/public.py` | `ABQ` and `NEAR`, the city that visitors see. Use a city, not your own position |
| `app/website.py` | `HOME`, the address of the home page |
| `app/push.py` | `SITE`, the address that alerts open |
| `splash-source/` | The Rocket Man home page is personal, so make your own |

**Phone alerts** need the website first. On the home screen, open the Website tab and press **Connect a phone**. On an iPhone (iOS 16.4 or later), add the website to the Home Screen from Safari, open that icon, choose Alerts and type the code. One phone can be connected at a time.

Without a website, `sudo seismo alert` sends alerts through the free ntfy app.

## 8. If you are not near Albuquerque

Recording, the screens, saving and the website work anywhere.

**Detecting quakes is different.** The program compares your sensors with a professional station that is close to us, IU.ANMO in Albuquerque. We have only measured how well that works in New Mexico. The further you are from that station, the less its waves look like yours.

To use a station near you, pick one that shares its data through [EarthScope](https://www.earthscope.org/). In `app/station.py`, change `LAT` and `LON`, and the network, station, location and channel codes in `fetch`. Delete the `albuquerque` folder in `/var/lib/seismograph` if there is one, then install again. The screen will still say "Albuquerque". We haven't tried this.

Fault lines on the map cover the United States only.

## 9. When something is wrong

Start with this. It checks the sensors, storage, clock and world list, and marks what to fix:

```
seismo check
```

| What you see | What to try |
|---|---|
| "no new adapter appeared" | Plug the sensor in only after the question, and press Enter once. Try another cable or socket |
| "data is not in the expected form" | Look at `first` in the line above it, and compare with [what the program needs](#1-will-my-equipment-work). What arrived is saved as `raw-vertical.txt` or `raw-horizontal.txt` in `/var/lib/seismograph` |
| Strange characters in `first` | The speed is not 9600 baud, or the adapter is the wrong kind (RS-232 or TTL) |
| "NOT RECORDING" or "No data" | Unplug that sensor's USB cable, wait a few seconds, and plug it into the same socket |
| "Not connected" | The sensor is in another socket. Put it back, or run `sudo seismo sensors` again |
| "Waiting for the clock" | The Pi has no internet time yet. It starts storing once the clock is right |
| The line is flat at the top or bottom | The sensor is at its limit. Lower the gain on your electronics, or level the sensor |
| One steady wave that never stops | The sensor rings on its own note. Add damping, or use the filter "Ringing removed" |
| The screen doesn't open on another computer | Run `sudo seismo screen home` again and use the address with numbers |
| No quakes detected | That is normal for home-built sensors most of the time. Quiet ground and good damping help most |

To see the program's own messages: `journalctl -u seismograph -n 50`.
