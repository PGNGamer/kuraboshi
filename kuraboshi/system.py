"""The machine underneath Kuraboshi.

Everything Kuraboshi needs to know about the real hardware goes through one of
these classes, so the rest of the code never cares which machine it is on.

PretendSystem: four made-up drives, for building and testing on any computer.
LinuxSystem:   the real server, installed from the Kuraboshi installer.
"""
import json
import math
import os
import shutil
import subprocess
import time
from pathlib import Path


from .specs import Specs


class SystemTrouble(Exception):
    """The machine couldn't do something. The text can be shown to people."""


class PretendSpecs:
    """A made-up machine for practice mode, busy and warm in a believable way."""
    def __init__(self):
        self.start = time.time()

    def look(self):
        t = time.time()
        rows = [("Processor", 58, 95, ""), ("Core group 1", 55, 95, ""), ("Core group 2", 49, 95, ""), ("Graphics", 44, 105, ""), ("Memory 1", 43, 85, ""), ("Memory 2", 45, 85, ""),
                ("M.2 drive", 47, 80, "Practice SSD 1 TB"), ("Wi-Fi", 41, 105, ""), ("Network port", 52, 105, "")]
        temps = []
        for i, (name, base, limit, detail) in enumerate(rows):
            temps.append({"name": name, "temp": round(base + 2 * math.sin(t / 19 + i)), "limit": limit, "state": "ok", "detail": detail, "highest": base + 9, "highest_at": self.start})
        return temps, [{"name": "Fan 1", "rpm": round(910 + 30 * math.sin(t / 11))}, {"name": "Fan 2", "rpm": 1240}]

    def all(self):
        temps, fans = self.look()
        t = time.time()
        return {
            "cpu": {"name": "Practice 16", "cores": 16, "threads": 32, "max_ghz": 5.7},
            "memory": [{"size": 32 * 1024**3, "type": "DDR5", "speed": 5600, "slot": f"DIMM {s}", "maker": "Practice"} for s in ("A2", "B2")],
            "board": "Practice board", "bios": "1.0", "graphics": ["Practice Graphics"], "controllers": ["Practice SAS controller"],
            "system": "Practice mode", "kernel": "", "temps": temps, "fans": fans, "load": round(14 + 9 * math.sin(t / 7)), "ghz": 4.9,
            "memory_use": {"total": 64 * 1024**3, "used": 11 * 1024**3, "cache": 21 * 1024**3}, "uptime": t - self.start + 200000,
            "network": [{"port": "eno1", "name": "Practice 5 Gbit", "wifi": False, "up": True, "mbit": 2500}, {"port": "wlan0", "name": "Practice Wi-Fi", "wifi": True, "up": False, "mbit": None}],
        }


class PretendSystem:
    name = "pretend"
    # Four 1.2 TB drives with one drive's worth of protection, like the real plan.
    capacity = int(3.3 * 1000**4)
    _base = [41, 42, 46, 44]
    # For game hosting: memory that can be given to game servers (a 128 GB
    # machine with 8 GB kept back for the system), and the address players use.
    sellable_gb = 120
    address = "play.nokaze.example"

    def __init__(self):
        self.extra = [0, 0, 0, 0]  # added heat per drive, for testing alerts
        self.was_shut_down = False
        self.specs = PretendSpecs()

    def disks(self):
        t = time.time()
        out = []
        for i, base in enumerate(self._base):
            wobble = math.sin(t / 37 + i * 1.7)  # drifts by about a degree
            out.append({
                "name": f"Drive {i + 1}",
                "temp": round(base + wobble + self.extra[i]),
                "health": "Good", "model": "Practice drive", "size": int(1.2e12),
            })
        return out

    def shut_down(self, reason):
        # The real system powers off here. The pretend one only remembers it.
        self.was_shut_down = True

    def restart(self):
        self.was_restarted = True

    # Practice storage is just a folder, and it is always there.
    check_every = 10
    confirm = 1
    size_ttl = 0

    def store(self, data):
        return Path(data)

    def ready(self):
        return True

    def usage(self):
        return None  # the core adds up the files itself

    def pool(self):
        return {"state": "ready", "health": "ONLINE"}

    def remote(self, age=None):
        return {"drives": {"state": "off"}, "away": {"state": "off"}, "plex": {"state": "off"}, "machines": {"state": "off"}}

    def plex_claim(self, code):
        pass

    def public_cert(self):
        return {"state": "away-off"}

    def fast(self):
        return {"state": "off"}

    def pools(self, age=None):
        return {"pools": [], "drives": {}, "move": {"state": "idle"}}

    def set_shares(self, plan):
        pass

    def open_files(self, user):
        return {}


class LinuxSystem:
    """The real server. The web program runs as an ordinary user; anything that
    needs full rights goes through one small helper program that only accepts a
    fixed list of actions (see installer/kuraboshi-helper)."""
    name = "linux"
    check_every = 30      # seconds between heat checks
    confirm = 2           # readings in a row at the limit before shutting down
    size_ttl = 300        # adding up big folders is slow, so remember it a while
    sellable_gb = 0
    address = "kuraboshi.local"
    apps = Path("/var/lib/kuraboshi-apps")      # the newest apps, kept there by kuraboshi-update
    CACHE = 20

    def __init__(self, helper=None, mount="/srv/kura"):
        self.mount = Path(mount)
        self._helper = helper or self._run
        self._cache = {}
        self.specs = Specs(memory=lambda: self._helper("memory"))

    @staticmethod
    def _run(*args, stdin=None):
        done = subprocess.run(["sudo", "-n", "/usr/local/sbin/kuraboshi-helper", *args],
                              capture_output=True, text=True, timeout=180, input=stdin or "")
        try:
            out = json.loads(done.stdout)
        except ValueError:
            raise SystemTrouble((done.stderr or "The server's helper didn't answer.").strip()[-300:])
        if isinstance(out, dict) and out.get("error"):
            raise SystemTrouble(out["error"])
        return out

    def _cached(self, what):
        at, value = self._cache.get(what, (0, None))
        if time.monotonic() - at > self.CACHE or value is None:
            value = self._helper(what)
            self._cache[what] = (time.monotonic(), value)
        return value

    # ---- drives ----
    def all_disks(self):
        """Every storage drive, whether it is in use or not."""
        return self._cached("disks")

    def disks(self):
        return [{"name": f"Drive {i + 1}", "temp": d["temp"], "health": d["health"], "serial": d["serial"],
                 "model": d["model"], "bad": d["bad_sectors"], "hours": d["hours"],
                 "path": d["path"], "size": d["size"], "own_limit": (d.get("warm_temp") or 80) if d.get("m2") else None}
                for i, d in enumerate(self.all_disks())]

    # ---- the storage made from them ----
    def store(self, data):
        return self.mount

    def ready(self):
        # Checked every time: if the storage isn't there, nothing may be
        # written, or files would silently land on the small system drive.
        return os.path.ismount(self.mount)

    def pool(self):
        return self._cached("pool")

    def usage(self):
        u = shutil.disk_usage(self.mount)
        return {"used": u.used, "total": u.used + u.free}

    def create_pool(self, layout, ids):
        self._cache.clear()
        self._helper("create", layout, *ids)
        self._cache.clear()

    def use_pool(self):
        self._cache.clear()
        self._helper("use")
        self._cache.clear()

    # ---- network drives, and the way in from outside ----
    def remote(self, age=None):
        at, value = self._cache.get("remote", (0, None))
        if value is None or time.monotonic() - at > self._age(age):
            value = self._helper("remote")
            self._cache["remote"] = (time.monotonic(), value)
        return value

    def set_remote(self, action):
        self._cache.pop("remote", None)
        self._helper("remote-" + action)

    def set_shares(self, plan):
        # Handed over on standard input, so passwords never show in the list of
        # running programs.
        self._helper("shares", stdin=json.dumps(plan))

    def open_files(self, user):
        return self._helper("open-files", user).get("files", {})

    def fast(self):
        at, value = self._cache.get("fast", (0, None))
        if value is None or time.monotonic() - at > min(self.CACHE, 4):
            before, value = (value or {}).get("state"), self._helper("fast")
            if value.get("state") != before:
                self._cache.pop("disks", None)      # a drive was taken into use or let go
            self._cache["fast"] = (time.monotonic(), value)
        return value

    def public_cert(self):
        return self._helper("public-cert")

    def _age(self, seconds):
        """How old an answer may be. Asking the system again can take seconds while a big
        copy is running, so what isn't pressing uses what the background check found."""
        return min(self.CACHE, 4) if seconds is None or self.CACHE < 0 else seconds

    def check(self):
        self._helper("check")

    def check_result(self):
        return self._helper("check-result")

    def pools(self, age=None):
        """Every pool, and which shared drive lives where."""
        at, value = self._cache.get("pools", (0, None))
        if value is None or time.monotonic() - at > self._age(age):
            value = {"pools": [], "drives": {}, "move": {"state": "idle"}, **self._helper("pools")}
            self._cache["pools"] = (time.monotonic(), value)
        return value

    def change_pools(self, action, what):
        try:
            return self._helper(action, stdin=json.dumps(what))
        finally:
            self._cache.clear()

    def set_fast(self, action, *disk):
        self._helper("fast-" + action, *disk)
        self._cache.clear()

    def plex_claim(self, code):
        self._cache.pop("remote", None)
        self._helper("plex-claim", stdin=code)

    def game(self, action, *args, stdin=None):
        return self._helper(action, *(str(a) for a in args), stdin=stdin)

    @staticmethod
    def memory_gb():
        with open("/proc/meminfo") as f:
            return int(f.readline().split()[1]) / 1024**2

    # ---- updates ----
    def updates(self):
        return self._helper("updates")

    def update(self, action):
        self._helper(*{"check": ["update-check"], "now": ["update-now"], "back": ["update-back"],
                       "auto-on": ["update-auto", "on"], "auto-off": ["update-auto", "off"], "key-off": ["update-key-off"], "apps": ["update-apps"]}[action])

    def update_key(self, text):
        self._helper("update-key", stdin=text)

    # ---- power ----
    def shut_down(self, reason):
        self._helper("poweroff")

    def restart(self):
        self._helper("reboot")


def make(kind):
    return {"pretend": PretendSystem, "linux": LinuxSystem}[kind]()
