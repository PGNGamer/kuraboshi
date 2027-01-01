"""What is special about BeamMP, the multiplayer mod for BeamNG.drive.

Only uses Python's own library, because installer/kuraboshi-game uses it too.
The server program comes from its makers' own releases on GitHub. Its settings
are handed over as environment variables, so the key it needs is never written
into a folder that plugins and backups can reach.
"""
import hashlib
import json
import re
import socket
import struct
import urllib.error
import urllib.request

from .mcfiles import fetch, fetch_json

RELEASES = "https://api.github.com/repos/BeamMP/BeamMP-Server/releases?per_page=20"
PROGRAM = "BeamMP-Server.ubuntu.24.04.x86_64"
LATEST = "https://github.com/BeamMP/BeamMP-Server/releases/latest/download/" + PROGRAM
OFFERED = 5         # the newest few versions
GAME = {"name": "BeamMP", "kind": "Driving", "port": 30814, "players": 8, "tint": "#B4501E"}
SIZES = [(1, "Enough for most servers"), (2, "Lots of plugins"), (4, "Very big plugins")]
KEY = re.compile(r"^[A-Za-z0-9-]{20,64}$")
PLAYER = re.compile(r"^[\w][\w.-]{0,39}$")
FILE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9 ._+()\[\]',&-]{0,120}(?<![. ])$")
MAP = re.compile(r"^/levels/([A-Za-z0-9_][A-Za-z0-9_ .-]{0,79})/info\.json$")
# The maps that come with the game
MAPS = {"gridmap_v2": "Grid Map", "west_coast_usa": "West Coast, USA", "east_coast_usa": "East Coast, USA", "italy": "Italy", "utah": "Utah, USA",
        "johnson_valley": "Johnson Valley", "jungle_rock_island": "Jungle Rock Island", "hirochi_raceway": "Hirochi Raceway",
        "automation_test_track": "Automation Test Track", "industrial": "Industrial Site", "small_island": "Small Island, USA", "derby": "Derby Arenas",
        "driver_training": "Driver Training", "snowy_mountain": "Snowy Mountain", "smallgrid": "Grid, Small, Pure"}

words = lambda most: lambda v: 0 < len(v.strip()) and len(v) <= most and v.isprintable()
number = lambda low, high: lambda v: v.isascii() and v.isdigit() and low <= int(v) <= high
yes_no = lambda v: v in ("true", "false")
# What the Settings tab offers, and what each may be
SETTINGS = {"name": words(100), "description": words(500), "map": lambda v: bool(MAP.match(v)), "max-players": number(1, 100), "max-cars": number(1, 50),
            "private": yes_no, "guests": yes_no, "tags": lambda v: bool(re.fullmatch(r"[\w -]{1,30}(,[\w -]{1,30}){0,9}", v))}
FIRST = {"name": "BeamMP server", "description": "A BeamMP server", "map": "/levels/gridmap_v2/info.json", "max-players": "8", "max-cars": "2",
         "private": "true", "guests": "false", "tags": "Freeroam"}
NAMES = {"name": "BEAMMP_NAME", "description": "BEAMMP_DESCRIPTION", "map": "BEAMMP_MAP", "max-players": "BEAMMP_MAX_PLAYERS",
         "max-cars": "BEAMMP_MAX_CARS", "private": "BEAMMP_PRIVATE", "guests": "BEAMMP_ALLOW_GUESTS", "tags": "BEAMMP_TAGS"}


def available():
    """The newest versions, with where each is and what it should add up to."""
    out = {}
    try:
        listed = fetch_json(RELEASES)
    except OSError:         # GitHub only answers so many of these for one address in an hour
        return {latest(): ""}
    for r in listed:
        found = re.fullmatch(r"v(\d+\.\d+\.\d+)", r.get("tag_name") or "")
        if not found or r.get("prerelease") or r.get("draft"):
            continue
        for a in r.get("assets") or []:
            if a.get("name") == PROGRAM:
                digest = str(a.get("digest") or "")
                out[found[1]] = digest[7:] if digest.startswith("sha256:") else ""
    newest = sorted(out, key=lambda v: [int(n) for n in v.split(".")], reverse=True)[:OFFERED]
    if not newest:
        raise ValueError("no versions")
    return {v: out[v] for v in newest}


class Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a):
        return None


def latest():
    """The newest version, from where its download leads. It says nothing about older ones."""
    request = urllib.request.Request(LATEST, method="HEAD", headers={"User-Agent": "Kuraboshi (github.com/PGNGamer/kuraboshi)"})
    try:
        urllib.request.build_opener(Stay).open(request, timeout=30).close()
        leads = ""
    except urllib.error.HTTPError as exc:
        if exc.code not in (301, 302, 303, 307, 308):
            raise
        leads = exc.headers.get("Location") or ""
    found = re.fullmatch(r"https://github\.com/BeamMP/BeamMP-Server/releases/download/v(\d+\.\d+\.\d+)/" + re.escape(PROGRAM), leads)
    if not found:
        raise ValueError("no versions")
    return found[1]


def program(version, digest=""):
    if not re.fullmatch(r"\d+\.\d+\.\d+", version or ""):
        raise ValueError("That version isn't known.")
    data = fetch(f"https://github.com/BeamMP/BeamMP-Server/releases/download/v{version}/{PROGRAM}", 200_000_000)
    if not data.startswith(b"\x7fELF") or (digest and hashlib.sha256(data).hexdigest() != digest):
        raise ValueError("The download doesn't match what its makers published.")
    return data


def environment(settings, port, key, ipv6=True):
    """Every setting, because it complains about each one that is missing."""
    have = {**FIRST, **{k: v for k, v in settings.items() if k in SETTINGS and SETTINGS[k](v)}}
    return {**{NAMES[k]: have[k] for k in NAMES}, "BEAMMP_PORT": str(int(port)), "BEAMMP_AUTH_KEY": key, "BEAMMP_IP": "::" if ipv6 else "0.0.0.0",
            "BEAMMP_LOG_CHAT": "true", "BEAMMP_DEBUG": "false", "BEAMMP_INFORMATION_PACKET": "true", "BEAMMP_RESOURCE_FOLDER": "Resources",
            "BEAMMP_IM_SCARED_OF_UPDATES": "true", "BEAMMP_UPDATE_REMINDER_TIME": "30d", "BEAMMP_PROVIDER_DISABLE_CONFIG": "true"}


def ask(port, timeout=1.5):
    """Who is online, asked the way the game's launcher does."""
    with socket.create_connection(("127.0.0.1", port), timeout) as s:
        s.settimeout(timeout)
        s.sendall(b"I")
        with s.makefile("rb") as f:
            head = f.read(4)
            if len(head) != 4:
                raise OSError("no answer")
            length = struct.unpack("<i", head)[0]
            if not 0 <= length <= 1_000_000:
                raise OSError("a strange answer")
            got = json.loads(f.read(length) or b"{}")
    names = [n for n in str(got.get("playerslist", "")).split(";") if PLAYER.match(n)]
    return {"online": int(got.get("players", 0)), "max": int(got.get("maxplayers", 0)), "names": names}


def trouble(lines):
    """What its messages say is wrong since it last started, in plain words."""
    last = max((i for i, line in enumerate(lines) if "BeamMP Server v" in line), default=0)
    recent = "\n".join(lines[last:])
    if "REFUSED the auth key" in recent and "Authenticated!" not in recent.rsplit("REFUSED the auth key", 1)[1]:
        return "BeamMP didn't accept the key, so nobody can join yet. Check it in Settings, and that no other server is using the same key."
    if "bind() failed" in recent or "Failed to open socket" in recent:
        return "Something else on the server is using this port, so nobody can join."
    return ""


def here():
    """This server's address at home. Nothing is sent: it only asks which way out would be used."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
        except OSError:
            return ""
