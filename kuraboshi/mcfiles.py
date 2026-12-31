"""Where Minecraft server files come from, and which Java each version needs.

Only uses Python's own library, because installer/kuraboshi-game uses it too.
Everything is downloaded from its maker: Mojang, Fabric and NeoForge.
"""
import hashlib
import json
import re
import urllib.request

MOJANG = "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
FABRIC = "https://meta.fabricmc.net/v2/versions"
NEOFORGE = "https://maven.neoforged.net"
KINDS = ["Plain", "Fabric", "NeoForge"]
# Older versions have a known hole (Log4Shell) that lets players take over the server.
OLDEST = (1, 18, 2)


def fetch(url, limit=300_000_000):
    request = urllib.request.Request(url, headers={"User-Agent": "Kuraboshi (github.com/PGNGamer/kuraboshi)"})
    with urllib.request.urlopen(request, timeout=30) as answer:
        data = answer.read(limit + 1)
    if len(data) > limit:
        raise OSError("The download is bigger than it should be.")
    return data


def fetch_json(url):
    return json.loads(fetch(url, 30_000_000))


def number(version):
    """1.21.1 as (1, 21, 1), or None for snapshots and the like."""
    return tuple(int(n) for n in version.split(".")) if re.fullmatch(r"\d+(\.\d+){1,3}", version or "") else None


def java_for(version):
    n = number(version) or (99,)
    return 25 if n >= (26, 1) else 21 if n >= (1, 20, 5) else 17


def neoforge_game(build):
    """Which Minecraft a NeoForge build is for: 21.1.265 is 1.21.1, 26.3.0.100 is 26.3."""
    n = [int(x) for x in re.findall(r"\d+", build.split("-")[0].split("+")[0])]
    if len(n) < 3:
        return None
    game = n[:3] if n[0] >= 26 else [1, *n[:2]]
    return ".".join(str(x) for x in (game[:-1] if game[-1] == 0 else game))


def neoforge_builds():
    """The newest build for each Minecraft version. Finished ones go before test ones."""
    best = {}
    for build in fetch_json(f"{NEOFORGE}/api/maven/versions/releases/net/neoforged/neoforge")["versions"]:
        game = neoforge_game(build)
        if not game or not re.fullmatch(r"[0-9A-Za-z.+-]+", build):
            continue
        rank = ("-" not in build, [int(x) for x in re.findall(r"\d+", build.split("-")[0].split("+")[0])])
        if game not in best or rank > best[game][0]:
            best[game] = (rank, build)
    return {game: build for game, (_, build) in best.items()}


def available():
    """The versions each kind can be, newest first."""
    out = {}
    released = [v["id"] for v in fetch_json(MOJANG)["versions"] if v["type"] == "release"]
    out["Plain"] = [v for v in released if (number(v) or ()) >= OLDEST]
    fabric = {v["version"] for v in fetch_json(f"{FABRIC}/game") if v["stable"]}
    out["Fabric"] = [v for v in out["Plain"] if v in fabric]
    builds = neoforge_builds()
    out["NeoForge"] = [v for v in out["Plain"] if v in builds]
    return out


def plain_details(version):
    entry = next(v for v in fetch_json(MOJANG)["versions"] if v["id"] == version)
    return fetch_json(entry["url"])


def java_needed(version):
    """Mojang says which Java a version needs. Without an answer, go by what is known."""
    try:
        return int(plain_details(version)["javaVersion"]["majorVersion"])
    except (OSError, ValueError, KeyError, StopIteration):
        return java_for(version)


def plain_jar(version):
    server = plain_details(version)["downloads"]["server"]
    data = fetch(server["url"])
    if hashlib.sha1(data).hexdigest() != server["sha1"]:
        raise OSError("The download is damaged, so it wasn't used.")
    return data


def fabric_jar(version):
    loader = next(v["loader"]["version"] for v in fetch_json(f"{FABRIC}/loader/{version}") if v["loader"]["stable"])
    installer = next(v["version"] for v in fetch_json(f"{FABRIC}/installer") if v["stable"])
    return loader, fetch(f"{FABRIC}/loader/{version}/{loader}/{installer}/server/jar")


def neoforge_installer(version):
    build = neoforge_builds()[version]
    return build, fetch(f"{NEOFORGE}/releases/net/neoforged/neoforge/{build}/neoforge-{build}-installer.jar")
