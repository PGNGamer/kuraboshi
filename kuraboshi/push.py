"""Wakes up phones that asked for alerts, through their maker's own message service.

The message is empty. It only says "look": the phone then asks this server what
happened, so Apple and Google never see what your server has to say.
"""
import base64
import json
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

from .problem import Problem

# Only the message services themselves, so nobody can make the server call somewhere else.
HOSTS = re.compile(r"(.+\.)?push\.apple\.com|fcm\.googleapis\.com|updates\.push\.services\.mozilla\.com|.+\.notify\.windows\.com")
ABOUT = "https://github.com/PGNGamer/kuraboshi"


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def check(endpoint):
    try:
        url = urllib.parse.urlsplit(endpoint)
        good = url.scheme == "https" and url.port in (None, 443) and not url.username and HOSTS.fullmatch(url.hostname or "") and len(endpoint) < 1000
    except ValueError:
        good = False
    if not good or not re.fullmatch(r"[!-~]+", endpoint):
        raise Problem("That isn't a message service Kuraboshi knows.")


def ssl(*args, stdin=None):
    return subprocess.run(["openssl", *args], input=stdin, capture_output=True, check=True, timeout=10).stdout


def public_key(pem):
    """The server's own key for messages, made the first time it is needed."""
    if not pem.exists():
        new = pem.with_suffix(".new")
        new.touch(mode=0o600)
        new.write_bytes(ssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256"))
        new.replace(pem)
    return ssl("pkey", "-in", str(pem), "-pubout", "-outform", "DER")[-65:]


def raw(der):
    """openssl's signature format, turned into the two plain numbers that are asked for."""
    out, at = b"", 2
    for _ in range(2):
        n = der[at + 1]
        out += der[at + 2:at + 2 + n].lstrip(b"\0").rjust(32, b"\0")
        at += 2 + n
    return out


def ticket(pem, endpoint):
    url = urllib.parse.urlsplit(endpoint)
    text = b64(json.dumps({"typ": "JWT", "alg": "ES256"}).encode()) + "." + b64(json.dumps(
        {"aud": f"{url.scheme}://{url.netloc}", "exp": int(time.time()) + 12 * 3600, "sub": ABOUT}).encode())
    return text + "." + b64(raw(ssl("dgst", "-sha256", "-sign", str(pem), stdin=text.encode())))


class Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def send(pem, endpoints, gone):
    key = b64(public_key(pem))
    call = urllib.request.build_opener(Stay).open
    for endpoint in endpoints:
        try:
            call(urllib.request.Request(endpoint, data=b"", method="POST", headers={
                "Authorization": f"vapid t={ticket(pem, endpoint)}, k={key}", "TTL": "86400", "Urgency": "high"}), timeout=5).close()
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 410):      # the phone took it back
                gone(endpoint)
            else:
                print(f"An alert was refused: {exc.code} {exc.read(200)!r}", flush=True)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            print(f"An alert couldn't be sent: {exc}", flush=True)
