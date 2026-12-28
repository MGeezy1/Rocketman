"""Alerts straight to one phone, with no app or company in between except the phone maker's own push service.

The phone signs up on the website with a code that only the home screen shows. The code works once, for an hour. What
the phone sends back (its push address and keys) and our signing key are secrets: they stay in one file that only the
recorder can read, and nothing here prints them. The text is encrypted for the phone, so Apple cannot read it.

Standards: RFC 8030 (sending), RFC 8291 and 8188 (encryption), RFC 8292 (signing),
https://developer.apple.com/documentation/usernotifications/sending-web-push-notifications-in-web-apps-and-browsers
"""
import base64, hmac, json, os, re, secrets, struct, threading, time
from urllib.parse import urlparse

SITE = "https://seismo.rocketman55.net"                      # who is sending, and what a tap on the alert opens
KEYS = "/var/lib/seismograph-keys"
# The only places an alert is ever sent to: Apple, and Google and Mozilla for a try on a computer.
SERVICES = re.compile(r"([a-z0-9-]+\.)*push\.apple\.com|fcm\.googleapis\.com|updates\.push\.services\.mozilla\.com")
LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"                 # none that look alike
LASTS, TRIES = 3600, 20


class Denied(Exception):
    """The sign-up is not accepted. The text is safe to show to a visitor, and why, for the log, holds no secrets."""
    why = ""


def b64(x):
    return base64.urlsafe_b64encode(x).rstrip(b"=").decode()


def unb64(x):
    return base64.urlsafe_b64decode(x + "=" * (-len(x) % 4))


def point(key):
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    return key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)


def private(number):
    from cryptography.hazmat.primitives.asymmetric import ec
    return ec.derive_private_key(int.from_bytes(number, "big"), ec.SECP256R1())


def encrypt(text, phone, auth, own=None, salt=None):
    """RFC 8291: only the phone with the matching private key can read it."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    own, salt = own or ec.generate_private_key(ec.SECP256R1()), salt or os.urandom(16)
    secret = own.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), phone))
    stretch = lambda key, salt, info, n: HKDF(hashes.SHA256(), n, salt, info).derive(key)
    ikm = stretch(secret, auth, b"WebPush: info\0" + phone + point(own), 32)
    key, nonce = stretch(ikm, salt, b"Content-Encoding: aes128gcm\0", 16), stretch(ikm, salt, b"Content-Encoding: nonce\0", 12)
    return salt + struct.pack(">IB", 4096, 65) + point(own) + AESGCM(key).encrypt(nonce, text + b"\2", None)


def signed(key, address):
    """RFC 8292: shows the push service that the sender is the one the phone signed up with."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, utils
    u = urlparse(address)
    claim = {"aud": f"{u.scheme}://{u.netloc}", "exp": int(time.time()) + 12 * 3600, "sub": SITE}
    body = ".".join(b64(json.dumps(x).encode()) for x in ({"typ": "JWT", "alg": "ES256"}, claim))
    r, s = utils.decode_dss_signature(key.sign(body.encode(), ec.ECDSA(hashes.SHA256())))
    return f"vapid t={body}.{b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}, k={b64(point(key))}"


def checked(sub):
    """The phone's push address and keys, or Denied when they are not what a phone would send."""
    try:
        address, phone, auth = sub["endpoint"], sub["keys"]["p256dh"], sub["keys"]["auth"]
        u = urlparse(address)
        if not (len(address) < 1000 and re.fullmatch(r"[!-~]+", address) and u.scheme == "https" and SERVICES.fullmatch(u.netloc)):
            raise ValueError
        encrypt(b"", unb64(phone), unb64(auth))              # fails unless the key is a real one
        if len(unb64(auth)) != 16:
            raise ValueError
        return {"endpoint": address, "p256dh": phone, "auth": auth}
    except (AttributeError, KeyError, TypeError, ValueError):
        raise Denied("This phone's sign-up could not be read. Please try again.") from None


class Phone:
    def __init__(self, cfg, post):
        """post(address, body, headers) sends, and raises alert.Gone when the phone does not accept alerts any more."""
        self.dir, self.post, self.lock = cfg.get("keys_dir", KEYS), post, threading.Lock()
        self.file = os.path.join(self.dir, "push.json")
        self.book, self.waiting = {"key": None, "phone": None, "since": None, "lost": None}, None
        try:
            with open(self.file) as f:
                self.book.update(json.load(f))
        except (OSError, ValueError):                        # none yet; the public page is not allowed to read it
            pass

    on = property(lambda self: bool(self.book["phone"]))

    def keep(self, **new):
        book = {**self.book, **new}
        os.makedirs(self.dir, exist_ok=True)
        for name, text, mode in (("push.pub", b64(point(private(unb64(book["key"])))), 0o644), ("push.json", json.dumps(book), 0o600)):
            path = os.path.join(self.dir, name)
            with os.fdopen(os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "w") as f:
                f.write(text)
            os.replace(path + ".new", path)
        self.book = book

    def code(self):
        """A new code for the home screen. An earlier one stops working."""
        with self.lock:
            if not self.book["key"]:
                self.keep(key=b64(secrets.token_bytes(31).rjust(32, b"\0")))     # always a valid number for this curve
            code = "".join(secrets.choice(LETTERS) for _ in range(8))
            self.waiting = {"code": code, "until": time.time() + LASTS, "tries": 0}
            return {"code": code[:4] + "-" + code[4:], "minutes": LASTS // 60}

    def join(self, code, sub):
        """A phone signs up from the website. This is all that a visitor can ever ask of the recorder."""
        with self.lock:
            w = self.waiting
            if not w or time.time() > w["until"] or w["tries"] >= TRIES:
                raise Denied("No code is active. Ask for a new one.")
            w["tries"] += 1
            if not hmac.compare_digest(re.sub(r"[^A-Z0-9]", "", str(code)[:40].upper()).encode(), w["code"].encode()):
                raise Denied("That code is not right. Please check it.")
            phone = checked(sub)
            try:
                self.send("Alerts are on. You get one when a quake is detected.", "on", phone)
            except Exception as e:
                no = Denied("The phone's push service did not accept this. Please try again.")
                no.why = str(e) if type(e).__module__ == "alert" or type(e) is OSError else type(e).__name__     # our own words only
                raise no from None
            self.waiting = None
            self.keep(phone=phone, since=time.time(), lost=None)

    def remove(self, lost=None):
        with self.lock:
            self.waiting = None
            if self.book["key"]:
                self.keep(phone=None, since=None, lost=lost)

    def send(self, text, tag, phone=None):
        phone = phone or self.book["phone"]
        # Newer iPhones show this form by themselves; older ones and other browsers show it through sw.js.
        body = json.dumps({"web_push": 8030, "notification": {"title": "Seismograph", "body": text, "navigate": SITE + "/live", "tag": tag}})
        self.post(phone["endpoint"], encrypt(body.encode(), unb64(phone["p256dh"]), unb64(phone["auth"])),
                  {"Content-Type": "application/octet-stream", "Content-Encoding": "aes128gcm", "TTL": "86400", "Urgency": "high",
                   "Authorization": signed(private(unb64(self.book["key"])), phone["endpoint"])})


def public_key(cfg):
    """What a phone needs to sign up. It is not a secret."""
    try:
        with open(os.path.join(cfg.get("keys_dir", KEYS), "push.pub")) as f:
            return f.read()
    except OSError:
        return None
