"""Real game servers on an installed Kuraboshi: Minecraft and BeamMP.

The rules (who may do what, mods, backups) are the game hosting ones. What is
different here is that the servers are real: installer/kuraboshi-game runs each
one shut in with only its own folder, and the helper starts and stops them.

A server's folder can hold anything a mod puts there, links included. So
nothing here ever follows a link out of it.

What only BeamMP does is in kuraboshi/beammp.py and at the end of this file.
"""
import json
import os
import re
import secrets
import shutil
import socket
import struct
import threading
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path

from . import beammp, mcfiles
from .core import Problem
from .hosting import GAME, MAX_SERVERS_EACH, NAME_OK, SCHEMA, Hosting
from .system import SystemTrouble

SIZES = [(2, "A few friends, no mods"), (4, "A few mods"), (6, "Most modpacks"), (8, "Bigger modpacks"), (12, "Big modpacks"), (16, "Very big modpacks"), (24, "Lots of players and mods")]
GAMES = {"Minecraft": GAME["Minecraft"], "BeamMP": beammp.GAME}
KEEP_FREE = 4       # GB for the system, the storage and Plex
PLAYER = re.compile(r"^[A-Za-z0-9_]{2,16}$")
# What the Settings tab offers, and what each may be
PROPS = {"motd": lambda v: 0 < len(v) <= 59 and v.isprintable() and "\\" not in v,
         "max-players": lambda v: v.isdigit() and 1 <= int(v) <= 200,
         "difficulty": lambda v: v in ("peaceful", "easy", "normal", "hard"),
         "gamemode": lambda v: v in ("survival", "creative", "adventure"),
         "white-list": lambda v: v in ("true", "false"),
         "view-distance": lambda v: v.isdigit() and 4 <= int(v) <= 24}
FIRST = {"motd": "", "max-players": "20", "difficulty": "normal", "gamemode": "survival", "white-list": "true", "view-distance": "10"}


def ping(port, timeout=1.5):
    """Ask a Minecraft server who is online, the way the game's server list does."""
    def varint(n):
        out = b""
        while True:
            n, low = n >> 7, n & 127
            out += bytes([low | (128 if n else 0)])
            if not n:
                return out

    def read(f):
        n = 0
        for shift in range(0, 35, 7):
            byte = f.read(1)
            if not byte:
                raise OSError("no answer")
            n |= (byte[0] & 127) << shift
            if byte[0] < 128:
                return n
        raise OSError("a strange answer")
    pack = lambda data: varint(len(data)) + data
    with socket.create_connection(("127.0.0.1", port), timeout) as s:
        s.settimeout(timeout)
        s.sendall(pack(b"\0" + varint(770) + pack(b"localhost") + struct.pack(">H", port) + b"\1") + pack(b"\0"))
        with s.makefile("rb") as f:
            read(f), read(f)
            length = read(f)
            if length > 1_000_000:
                raise OSError("a strange answer")
            players = json.loads(f.read(length)).get("players") or {}
    names = [p.get("name", "") for p in players.get("sample") or [] if PLAYER.match(str(p.get("name", "")))]
    return {"online": int(players.get("online", 0)), "max": int(players.get("max", 0)), "names": names}


class Runner:
    """The servers that are really running."""
    name = "real"

    def __init__(self, system):
        self.system = system
        self.at, self.now = 0, {}
        self.pings, self.cpu, self.asked = {}, {}, {}
        self.lock = threading.Lock()

    def states(self, fresh=False):
        with self.lock:
            if fresh or time.monotonic() - self.at > 2:
                before, was = self.now, self.at
                self.now, self.at = self.system.game("games"), time.monotonic()
                for sid, s in self.now.items():
                    spent = s["cpu"] - before.get(sid, {}).get("cpu", s["cpu"])
                    self.cpu[sid] = max(0, round(spent / 1e7 / max(0.5, self.at - was) / (os.cpu_count() or 1)))
            return self.now

    def _one(self, sid):
        return self.states().get(str(sid), {})

    def started_before(self, sid):
        return str(sid) in self.states()

    def running(self, sid):
        s = self._one(sid)
        return s.get("state") in ("active", "activating", "deactivating", "reloading") and s.get("sub") != "auto-restart"

    def failed(self, sid):
        s = self._one(sid)
        return s.get("state") == "failed" or s.get("sub") == "auto-restart"

    def start(self, server):
        self.asked[server["id"]] = time.monotonic()
        self.pings.pop(server["id"], None)
        self.system.game("game-start", server["id"], server["size"], server["java"])
        self.states(fresh=True)

    def just_asked(self, sid):
        """Told to start a moment ago, so not being on yet says nothing."""
        return time.monotonic() - self.asked.get(sid, -99) < 8

    def stop(self, sid):
        self.asked.pop(sid, None)
        self.pings.pop(sid, None)
        if self.running(sid) or self.failed(sid):
            self.system.game("game-stop", sid)
            self.states(fresh=True)

    def status(self, sid, port, game="Minecraft"):
        """Who is online, or None while it is still starting."""
        if not self.running(sid):
            return None
        at, got = self.pings.get(sid, (0, None))
        if time.monotonic() - at > 4:
            try:
                got = (beammp.ask if game == "BeamMP" else ping)(port)
            except (OSError, ValueError, TypeError, AttributeError, struct.error):
                got = None
            self.pings[sid] = (time.monotonic(), got)
        return got

    def players(self, sid):
        got = self.pings.get(sid, (0, None))[1]
        return got["names"] if got and self.running(sid) else []

    def console(self, sid):
        return self.system.game("game-log", sid)["lines"]

    def command(self, sid, text):
        self.system.game("game-command", sid, stdin=text)

    def kick(self, sid, name, ok=PLAYER):
        if not ok.match(name or ""):
            raise Problem("That isn't a player's name.")
        self.command(sid, "kick " + name)

    def usage(self, sid):
        if not self.running(sid):
            return {"mem": 0.0, "cpu": 0}
        return {"mem": round(self._one(sid).get("memory", 0) / 1024**3, 1), "cpu": min(100, self.cpu.get(str(sid), 0))}


class Minecraft(Hosting):
    def __init__(self, core, runner=None):
        core.con.executescript(SCHEMA + "create table if not exists server_java(server_id integer primary key, java integer not null);"
                               "create table if not exists server_beam(server_id integer primary key, settings text not null, key text not null, digest text not null default '');")
        self.core = core
        self.runner = runner or Runner(core.system)
        self.machines_memory = lambda: 0      # what virtual machines use right now
        self.busy = {}       # one long job at a time for each server
        self._versions = {}
        self._looked = {}    # when each BeamMP server was last looked at for changes
        self._maps_in = {}
        self.fetch_versions = mcfiles.available
        self.fetch_beammp = beammp.available
        self.fetch_java = mcfiles.java_needed

    # ---- where things are: on the storage, so they are as safe as your files ----
    @property
    def dir(self):
        if not self.core.system.ready():
            raise Problem("The storage isn't available, so game servers can't run.", 503)
        self.core.need_fast_ready()
        return self.core.store / "minecraft"

    def folder(self, sid):
        return self.dir / str(sid) / "server"

    def backup_path(self, sid, bid):
        self.core.need_drive("games")
        return self.core.drive_dir / "games" / "Minecraft backups" / str(sid) / (bid + ".zip")

    def _lock(self, sid):
        return self.busy.setdefault(sid, threading.RLock())

    # ---- kinds and versions ----
    def versions(self, game="Minecraft"):
        at, got = self._versions.get(game, (0, None))
        if got is None or time.monotonic() - at > 6 * 3600:
            fetch, kept = (self.fetch_beammp, "beammp_versions") if game == "BeamMP" else (self.fetch_versions, "mc_versions")
            try:
                got = fetch()
                self.core.set_setting(kept, got)
            except (OSError, ValueError, KeyError):
                got = got or self.core.setting(kept)
                if not got:
                    raise Problem(f"The list of {game} versions couldn't be loaded. Is the server connected to the internet?", 503)
            self._versions[game] = (time.monotonic(), got)
        return got

    def games(self, user):
        """One game's list not loading must not hide the other game."""
        out = []
        for name, about in GAMES.items():
            g = {**about, "offered": True, "servers": 0, "sizes": [{"gb": gb, "fit": fit} for gb, fit in self._sizes(name)]}
            try:
                v = self.versions(name)
                if name == "BeamMP":
                    g.update(versions=list(v), maps=[[f"/levels/{k}/info.json", text] for k, text in beammp.MAPS.items()])
                else:
                    g.update(flavors=[k for k in mcfiles.KINDS if v.get(k)], versions=v["Plain"], by_flavor=v)
            except Problem as exc:
                g["problem"] = str(exc)
            out.append(g)
        return out

    @staticmethod
    def _sizes(game):
        return beammp.SIZES if game == "BeamMP" else SIZES

    def sizes(self, user):
        return [{"gb": gb, "fit": fit, "price": 0} for gb, fit in SIZES]

    def memory(self):
        rows = self._rows("select id, size from servers")
        total = max(0, int(self.core.system.memory_gb() - KEEP_FREE))
        yours = sum(r["size"] for r in rows)
        total = max(yours, total - self.machines_memory())
        return {"total": total, "sold": 0, "yours": yours, "left": max(0, total - yours), "in_use": 0}

    def _view(self, s, owner_ids=None):
        on, got = self.runner.running(s["id"]), self.runner.status(s["id"], s["port"], s["game"])
        use = self.runner.usage(s["id"])
        who = self.core.user_by_id(s["user_id"])
        # BeamMP ends without complaint when something is wrong, such as its port being taken.
        gone = s["game"] == "BeamMP" and s["wanted"] and self.runner.started_before(s["id"])
        state = "running" if got else "starting" if on or self.runner.just_asked(s["id"]) else "failed" if self.runner.failed(s["id"]) or gone else "stopped"
        return {"id": s["id"], "name": s["name"], "game": s["game"], "flavor": s["flavor"], "version": s["version"], "size": s["size"], "port": s["port"],
                "address": f"{beammp.here()}:{s['port']}" if s["game"] == "BeamMP" else None, "running": on, "state": state, "players": got["online"] if got else 0, "max_players": got["max"] if got else 0,
                "mem": use["mem"], "cpu": use["cpu"], "tint": GAMES[s["game"]]["tint"], "has_mods": s["flavor"] != "Plain", "price": 0,
                "restart_needed": bool(s["restart_needed"]), "who": who["name"] if who else "", "suspended": False,
                "auto_backup": bool(s["auto_backup"]), "keep": s["keep"]}

    def mine(self, user):
        everyone = user["level"] == "owner"
        return [self._view(s) for s in self._rows("select * from servers where ? or user_id=? order by id", int(everyone), user["id"])]

    # ---- making and running ----
    def create(self, user, name, game, size, flavor="", version="", eula=False, key="", settings=None):
        name = (name or "").strip()
        if not NAME_OK.match(name):
            raise Problem("Give the server a name of up to 40 characters.")
        if game not in GAMES:
            raise Problem("That game isn't offered.", 404)
        if size not in [gb for gb, _ in self._sizes(game)]:
            raise Problem("Pick one of the sizes.")
        if game == "BeamMP":
            flavor, java, keep = "BeamMP", 0, 3
            version = version or next(iter(self.versions(game)))
            if version not in self.versions(game):
                raise Problem("Pick one of the versions listed.")
            settings = {**beammp.FIRST, "name": name, **self._beam_checked(settings or {})}
            self._beam_key(key)
        else:
            if not eula:
                raise Problem("Minecraft's makers ask you to accept their EULA before running a server.")
            flavor, keep = flavor or "Plain", 7
            if version not in self.versions().get(flavor, []):
                raise Problem("Pick one of the kinds and versions listed.")
            java = self.fetch_java(version)
        base = self.dir
        with self.core.lock:
            if size > self.memory()["left"]:
                raise Problem("There isn't that much memory left on the server. Try a smaller size.", 409)
            if self.core.q("select count(*) n from servers where user_id=?", user["id"])[0]["n"] >= MAX_SERVERS_EACH:
                raise Problem(f"That's the limit of {MAX_SERVERS_EACH} servers per person.", 409)
            used = {r["port"] for r in self.core.q("select port from servers")}
            port = next(p for p in range(GAMES[game]["port"], GAMES[game]["port"] + 400) if p not in used)
            sid = self.core.x("insert into servers(user_id,name,game,flavor,version,size,port,wanted,created,keep) values(?,?,?,?,?,?,?,1,?,?)",
                              user["id"], name, game, flavor, version, size, port, time.time(), keep).lastrowid
            self.core.x("insert or replace into server_java values(?,?)", sid, java)
            if game == "BeamMP":
                self.core.x("insert or replace into server_beam values(?,?,?,?)", sid, json.dumps(settings), key.strip(), self.versions(game)[version])
        folder = base / str(sid) / "server"
        folder.mkdir(parents=True, exist_ok=True)
        if game == "BeamMP":
            for part in ("Client", "Server"):
                (folder / "Resources" / part).mkdir(parents=True, exist_ok=True)
        else:
            self._write_kind(sid, flavor, version)
            self._put(folder, "eula.txt", "eula=true\n")
            self._put_props(sid, {**FIRST, "motd": "".join(c for c in name if c.isprintable() and c != "\\") or "Minecraft"}, port)
            if flavor != "Plain":
                (folder / "mods").mkdir(exist_ok=True)
        self.core.log("minecraft", f"{user['name']} made the {game} server {name}.")
        self._start(sid)
        return self.detail(user, sid)

    def _write_kind(self, sid, flavor, version):
        """Read by the server's own starter. It is outside the folder that mods can change."""
        path = self.dir / str(sid) / "setup.json"
        path.write_text(json.dumps({"flavor": flavor, "version": version}))
        os.chmod(path, 0o644)

    def _row(self, sid):
        return self._rows("select s.*, coalesce(j.java, 25) java from servers s left join server_java j on j.server_id=s.id where s.id=?", sid)[0]

    def _start(self, sid):
        s = self._row(sid)
        if s["game"] == "BeamMP":
            self._beam_ready(s)
        else:
            self._put_props(sid, {}, s["port"])
        self.runner.start(s)

    def power(self, user, sid, action):
        self._get(user, sid)
        if action not in ("start", "stop", "restart"):
            raise Problem("That isn't start, stop or restart.")
        with self._lock(sid):
            if action != "start":
                self.runner.stop(sid)
            if action != "stop" and not self.runner.running(sid):
                self._start(sid)
            self.core.x("update servers set wanted=?, restart_needed=0 where id=?", int(action != "stop"), sid)
        return self.detail(user, sid)

    def keep_running(self):
        """After the server was restarted, bring back what was running."""
        if not self.core.system.ready() or self.core.system.fast().get("state") in self.core.FAST_WORDS:
            return
        for s in self._rows("select id from servers where wanted=1"):
            if not self.runner.started_before(s["id"]):
                try:
                    self._start(s["id"])
                except (Problem, SystemTrouble, OSError) as exc:      # the others still get their turn
                    print(f"Game server {s['id']} didn't start: {exc}", flush=True)

    def _forget(self, sid):
        with self._lock(sid):
            self.core.system.game("game-forget", sid)
            for r in self.core.q("select id from backups where server_id=?", sid):
                self._drop_backup(sid, r["id"])
            place = self.backup_path(sid, "x").parent
            if place.is_dir() and not any(place.iterdir()):
                place.rmdir()
            self.core.x("delete from server_java where server_id=?", sid)
            self.core.x("delete from server_beam where server_id=?", sid)
            self.core.x("delete from servers where id=?", sid)

    def remove(self, user, sid):
        s = self._get(user, sid)
        self._forget(sid)
        self.core.log("minecraft", f"{user['name']} deleted the {s['game']} server {s['name']}.")

    def forget_user(self, uid):
        for s in self._rows("select id from servers where user_id=?", uid):
            self._forget(s["id"])

    # ---- console ----
    def console(self, user, sid):
        s = self._get(user, sid)
        got, lines = self.runner.status(sid, s["port"], s["game"]), self.runner.console(sid)
        return {"running": self.runner.running(sid), "state": self._view(s)["state"], "lines": lines,
                "trouble": beammp.trouble(lines) if s["game"] == "BeamMP" and s["wanted"] else "", "players": self.runner.players(sid),
                "online": got["online"] if got else 0, "usage": self.runner.usage(sid)}

    def command(self, user, sid, text):
        if self._get(user, sid)["game"] == "BeamMP" and (text or "").strip() == "exit":
            self.power(user, sid, "stop")       # so it isn't taken for a server that broke
        else:
            super().command(user, sid, text)

    def kick(self, user, sid, name):
        self._running(user, sid)
        self.runner.kick(sid, name, beammp.PLAYER if self._get(user, sid)["game"] == "BeamMP" else PLAYER)

    def _minecraft_only(self, s):
        if s["game"] != "Minecraft":
            raise Problem("Only Minecraft servers have that.", 409)

    def player(self, user, sid, name, action):
        """Let someone in, or make them an operator."""
        self._minecraft_only(self._get(user, sid))
        self._running(user, sid)
        if not PLAYER.match(name or ""):
            raise Problem("Minecraft names are 2 to 16 letters, numbers and underscores.")
        words = {"allow": "whitelist add ", "remove": "whitelist remove ", "op": "op ", "deop": "deop "}
        if action not in words:
            raise Problem("That isn't something this page does.")
        self.runner.command(sid, words[action] + name)

    # ---- files in a server's folder, without ever following a link ----
    @staticmethod
    def _put(folder, name, text):
        tmp = folder / f".kura-{secrets.token_hex(6)}"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, folder / name)      # a link by that name is replaced, not followed

    @staticmethod
    def _get_text(folder, name):
        try:
            fd = os.open(folder / name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        except OSError:
            return ""
        with os.fdopen(fd, encoding="utf-8", errors="replace") as f:
            return f.read(200_000)

    def _props(self, sid):
        out = {}
        for line in self._get_text(self.folder(sid), "server.properties").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v
        return out

    def _put_props(self, sid, changes, port):
        have = self._props(sid)
        want = {**have, **{k: v if v.isascii() else "".join(c if c.isascii() else f"\\u{ord(c):04x}" for c in v if ord(c) < 65536) for k, v in changes.items()},
                "server-port": str(port), "enforce-whitelist": have.get("enforce-whitelist", "true")}
        if want != have:
            self._put(self.folder(sid), "server.properties", "".join(f"{k}={v}\n" for k, v in want.items()))

    def props(self, user, sid):
        if self._get(user, sid)["game"] == "BeamMP":
            return self._beam_settings(sid)
        have = {**FIRST, **self._props(sid)}
        undo = lambda v: re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m[1], 16)), v).replace("\\:", ":").replace("\\=", "=")
        return {k: undo(have[k]) for k in PROPS}

    def set_props(self, user, sid, changes):
        s = self._get(user, sid)
        if s["game"] == "BeamMP":
            self._beam_save(sid, changes)
            return self.props(user, sid)
        for k, v in changes.items():
            if k not in PROPS or not isinstance(v, str) or not PROPS[k](v):
                raise Problem("One of those settings isn't valid.")
        self._put_props(sid, changes, s["port"])
        self._changed(sid)
        return self.props(user, sid)

    def _mods_dir(self, user, sid):
        s = self._get(user, sid)
        self._minecraft_only(s)
        if s["flavor"] == "Plain":
            raise Problem("This server doesn't take mods. Change its kind to Fabric or NeoForge first.", 409)
        d = self.folder(sid) / "mods"
        if d.is_symlink():
            raise Problem("This server's mods folder is a link to somewhere else, so it isn't used.", 409)
        d.mkdir(exist_ok=True)
        return s, d

    def set_kind(self, user, sid, flavor, version):
        s = self._get(user, sid)
        if s["game"] == "BeamMP":
            return self._beam_version(user, s, version)
        if version not in self.versions().get(flavor, []):
            raise Problem(f"{flavor} doesn't have that version. Pick one from its list.")
        if (flavor, version) == (s["flavor"], s["version"]):
            return
        java = self.fetch_java(version)
        self.backup(user, sid, "Before changing kind")
        self._write_kind(sid, flavor, version)
        self.core.x("insert or replace into server_java values(?,?)", sid, java)
        self.core.x("update servers set flavor=?, version=? where id=?", flavor, version, sid)
        self._changed(sid)

    # ---- backups: zip files in the Game servers drive ----
    def backup(self, user, sid, kind="Made by you"):
        self._get(user, sid)
        return self._backup(sid, kind)

    SKIP = {"libraries", "versions", ".fabric", "logs", "crash-reports", ".cache", "server.jar", ".kura-installed"}      # downloaded again when needed
    BEAM_SKIP = {"BeamMP-Server", ".kura-installed", "Server.log", "logs", "ServerConfig.toml"}

    def _backup(self, sid, kind):
        with self._lock(sid):
            folder, s = self.folder(sid), self._row(sid)
            # A Minecraft world is always being written. BeamMP only has mods and plugins.
            on = s["game"] == "Minecraft" and self.runner.running(sid) and self.runner.status(sid, s["port"]) is not None
            if on:       # have it write everything down, and hold still
                seen = sum("Saved the game" in line for line in self.runner.console(sid))
                self.runner.command(sid, "save-off")
                self.runner.command(sid, "save-all flush")
                for _ in range(60):
                    time.sleep(0.5)
                    if sum("Saved the game" in line for line in self.runner.console(sid)) > seen:
                        break
            try:
                self.core.system.game("game-tidy", sid)
                bid = time.strftime("%Y-%m-%d %H.%M ") + kind.lower() + " " + secrets.token_hex(3)
                target = self.backup_path(sid, bid)
                target.parent.mkdir(parents=True, exist_ok=True)
                part = target.with_suffix(".part")
                try:
                    with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED, compresslevel=2, strict_timestamps=False) as z:
                        self._zip(folder, z, self.BEAM_SKIP if s["game"] == "BeamMP" else self.SKIP)
                    os.replace(part, target)
                finally:
                    part.unlink(missing_ok=True)
            finally:
                if on:
                    self.runner.command(sid, "save-on")
            self.core.x("insert into backups values(?,?,?,?,?)", bid, sid, time.time(), kind, target.stat().st_size)
            return bid

    def _zip(self, folder, z, skip):
        for root, dirs, files, at in os.fwalk(folder, follow_symlinks=False):
            rel = os.path.relpath(root, folder)
            if rel == ".":
                dirs[:] = [d for d in dirs if d not in skip]
                files = [f for f in files if f not in skip]
            for name in files:
                try:
                    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=at)
                except OSError:
                    continue        # a link, or gone a moment ago
                with os.fdopen(fd, "rb") as src:
                    if not os.path.isfile(f"/proc/self/fd/{fd}") or name == "session.lock":
                        continue
                    with z.open(os.path.normpath(os.path.join(rel, name)), "w", force_zip64=True) as dst:
                        shutil.copyfileobj(src, dst, 1 << 20)

    def backups(self, user, sid):
        self._get(user, sid)
        rows = self._rows("select id, at, kind, size from backups where server_id=? order by at desc, rowid desc", sid)
        # Someone may have removed one from the drive itself.
        return [r for r in rows if self.backup_path(sid, r["id"]).is_file()]

    def _backup_row(self, user, sid, bid):
        row = super()._backup_row(user, sid, bid)
        if not self.backup_path(sid, bid).is_file():
            raise Problem("That backup is gone.", 404)
        return row

    def upload_target(self, user, sid):
        self._get(user, sid)
        self.dir

    def backup_added(self, user, sid, tmp):
        """A zip from somewhere else: a world, or a whole server folder."""
        self._get(user, sid)
        try:
            with zipfile.ZipFile(tmp) as z:
                self._check_zip(z)
        except zipfile.BadZipFile:
            raise Problem("That isn't a zip file that can be read.")
        bid = time.strftime("%Y-%m-%d %H.%M ") + "uploaded " + secrets.token_hex(3)
        target = self.backup_path(sid, bid)
        target.parent.mkdir(parents=True, exist_ok=True)
        self._bring(tmp, target)
        self.core.x("insert into backups values(?,?,?,?,?)", bid, sid, time.time(), "Uploaded", target.stat().st_size)

    def _check_zip(self, z):
        total = 0
        for info in z.infolist():
            parts = info.filename.replace("\\", "/").split("/")
            if info.filename.startswith("/") or ".." in parts or ":" in parts[0]:
                raise Problem("That zip has a file path that isn't allowed.")
            total += info.file_size
        if total > shutil.disk_usage(self.dir if self.dir.exists() else self.core.store).free * 0.9:
            raise Problem("There isn't enough room for that.", 409)

    def restore(self, user, sid, bid):
        s = self._get(user, sid)
        beam = s["game"] == "BeamMP"
        self._backup_row(user, sid, bid)
        with self._lock(sid):
            with zipfile.ZipFile(self.backup_path(sid, bid)) as z:
                self._check_zip(z)
                was_on = self.runner.running(sid)
                self._backup(sid, "Before a restore")
                self.runner.stop(sid)
                self.core.system.game("game-tidy", sid)
                folder = self.folder(sid)
                new = folder.with_name("server.new")
                shutil.rmtree(new, ignore_errors=True)
                new.mkdir()
                z.extractall(new)
                inside = list(new.iterdir())
                if len(inside) == 1 and inside[0].is_dir() and inside[0].name != ("Resources" if beam else "world"):      # zipped together with its folder
                    os.rename(inside[0], folder.with_name("server.in"))
                    new.rmdir()
                    os.rename(folder.with_name("server.in"), new)
                if beam and not (new / "Resources").is_dir():
                    shutil.rmtree(new, ignore_errors=True)
                    if was_on:
                        self._start(sid)
                    raise Problem("That zip has no Resources folder in it, so it isn't from a BeamMP server.")
                if not beam and (new / "level.dat").is_file():       # a world on its own goes where the server looks for it
                    os.rename(new, folder.with_name("server.in"))
                    new.mkdir()
                    os.rename(folder.with_name("server.in"), new / "world")
                # Only a world: the rest stays as it was. A whole server: just the program does.
                whole, skip = beam or (new / "server.properties").is_file(), self.BEAM_SKIP if beam else self.SKIP
                for p in list(folder.iterdir()):
                    if (p.name in skip or not whole) and p.name != "world" and not os.path.lexists(new / p.name):
                        os.rename(p, new / p.name)
                if not beam:
                    self._put(new, "eula.txt", "eula=true\n")          # accepted when the server was made
                old = folder.with_name("server.old")
                shutil.rmtree(old, ignore_errors=True)
                os.rename(folder, old)
                os.rename(new, folder)
                shutil.rmtree(old, ignore_errors=True)
            if was_on:
                self._start(sid)
            self.core.x("update servers set restart_needed=0 where id=?", sid)
        self.core.log("minecraft", f"{user['name']} restored a backup of {s['name']}.")

    def run_due_backups(self, now=None):
        if not self.core.system.ready() or self.core.system.fast().get("state") in self.core.FAST_WORDS:
            return 0
        now = now or time.time()
        if time.localtime(now).tm_hour < 4:
            return 0
        made = 0
        for s in self._rows("select id, game, keep, created from servers where auto_backup=1"):
            last = self.core.q("select max(at) m from backups where server_id=? and kind like 'Automatic%'", s["id"])[0]["m"] or s["created"]
            if now - last > 23 * 3600:
                if s["game"] == "BeamMP" and not self._beam_changed(s["id"], last, now):
                    continue            # mods can be very big, so the same ones aren't kept over and over
                try:
                    self._backup(s["id"], "Automatic")
                except (Problem, SystemTrouble, OSError) as exc:
                    self.core.log("minecraft", f"An automatic backup didn't work: {exc}")
                    self.core.x("insert into backups values(?,?,?,?,?)", "failed " + secrets.token_hex(6), s["id"], now, "Automatic, failed", 0)
                    continue
                self._prune(s["id"], s["keep"])
                made += 1
        return made

    # ---- what only BeamMP has ----
    def _beam(self, sid):
        row = self._rows("select * from server_beam where server_id=?", sid)[0]
        return {**beammp.FIRST, **json.loads(row["settings"])}, row["key"], row["digest"]

    def _beam_checked(self, changes):
        for k, v in changes.items():
            if k not in beammp.SETTINGS or not isinstance(v, str) or not beammp.SETTINGS[k](v):
                raise Problem("One of those settings isn't valid.")
        return changes

    def _beam_key(self, key, sid=0):
        key = (key or "").strip()
        if not beammp.KEY.match(key):
            raise Problem("Paste the key from BeamMP's Keymaster. It is letters and numbers with dashes in between.")
        if self._rows("select 1 from server_beam where key=? and server_id<>?", key, sid):
            raise Problem("Another server here already uses that key. Each key is for one server, so make a new one.", 409)
        return key

    def _beam_settings(self, sid):
        settings, key, _ = self._beam(sid)
        maps = [[f"/levels/{k}/info.json", text] for k, text in beammp.MAPS.items()] + [[f"/levels/{k}/info.json", k + ", from your mods"] for k in self._beam_maps(sid)]
        # The key itself never leaves the server again, only enough to know it by.
        return {**{k: settings[k] for k in beammp.SETTINGS}, "key_end": key[-4:], "maps": maps}

    def _beam_save(self, sid, changes):
        changes = dict(changes)
        new_key = changes.pop("key", "")
        have, key, digest = self._beam(sid)
        have.update(self._beam_checked(changes))
        if new_key:
            key = self._beam_key(new_key, sid)
        self.core.x("insert or replace into server_beam values(?,?,?,?)", sid, json.dumps(have), key, digest)
        self._changed(sid)

    def _beam_version(self, user, s, version):
        if version not in self.versions("BeamMP"):
            raise Problem("Pick one of the versions listed.")
        if version != s["version"]:
            self.core.x("update servers set version=? where id=?", version, s["id"])
            self.core.x("update server_beam set digest=? where server_id=?", self.versions("BeamMP")[version], s["id"])
            self._changed(s["id"])

    def _beam_ready(self, s):
        """Put down what its starter reads. All of it is outside the folder plugins can change."""
        settings, key, digest = self._beam(s["id"])
        place = self.dir / str(s["id"])
        self._put(place, "setup.json", json.dumps({"game": "BeamMP", "flavor": "BeamMP", "version": s["version"], "digest": digest, "port": s["port"], "settings": settings}))
        os.chmod(place / "setup.json", 0o644)
        self._put(place, "key", key)
        os.chmod(place / "key", 0o600)

    @contextmanager
    def _within(self, sid, *parts):
        """A folder inside the server's, reached one step at a time without taking a
        link, and held open, so nothing running in there can swap it for another."""
        fd = os.open(self.folder(sid), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for part in parts:
                try:
                    os.mkdir(part, 0o770, dir_fd=fd)
                except FileExistsError:
                    pass
                try:
                    deeper = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                except OSError:
                    raise Problem(f"This server's {part} folder is a link to somewhere else, so it isn't used.", 409)
                os.close(fd)
                fd = deeper
            yield Path(f"/proc/self/fd/{fd}")
        finally:
            os.close(fd)

    def _beam_maps(self, sid):
        """Maps that come with the mods, found by what is in their zip files."""
        out = set()
        with self._within(sid, "Resources", "Client") as d:
            for p in d.glob("*.zip"):
                st = p.lstat()
                if p.is_symlink() or not p.is_file():
                    continue
                known = (sid, p.name, st.st_size, st.st_mtime_ns)
                if known not in self._maps_in:
                    try:
                        with zipfile.ZipFile(p) as z:
                            self._maps_in[known] = {m[1] for m in (beammp.MAP.match("/" + n) for n in z.namelist()) if m}
                    except (zipfile.BadZipFile, OSError, ValueError):
                        self._maps_in[known] = set()
                out |= self._maps_in[known]
        return sorted(out - set(beammp.MAPS), key=str.lower)

    def _beam_changed(self, sid, since, now):
        if now - self._looked.get(sid, 0) < 3600:
            return False
        self._looked[sid] = now
        for root, dirs, files, at in os.fwalk(self.folder(sid), follow_symlinks=False):
            if root == str(self.folder(sid)):
                dirs[:] = ["Resources"] if "Resources" in dirs else []
                continue
            for name in [".", *files]:
                try:
                    if name != "mods.json" and os.stat(name, dir_fd=at, follow_symlinks=False).st_mtime > since:
                        return True
                except OSError:
                    pass
        return False

    # Mods for the players' games are zip files in Resources/Client, plugins for the
    # server are folders in Resources/Server. Switched off ones wait in Resources/Off.
    WHERE = {"mod": "Client", "plugin": "Server"}

    def mods(self, user, sid):
        if self._get(user, sid)["game"] != "BeamMP":
            return super().mods(user, sid)
        out = []
        for kind, part in self.WHERE.items():
            for on, place in ((True, ("Resources", part)), (False, ("Resources", "Off", part))):
                with self._within(sid, *place) as d:
                    for p in d.iterdir():
                        if p.is_symlink():
                            continue
                        if kind == "mod" and p.is_file() and p.name.lower().endswith(".zip"):
                            out.append({"name": p.name, "kind": kind, "on": on, "size": p.lstat().st_size})
                        elif kind == "plugin" and p.is_dir() and not p.name.startswith("."):
                            total = sum(os.stat(f, dir_fd=at, follow_symlinks=False).st_size for _, _, files, at in os.fwalk(p, follow_symlinks=False) for f in files)
                            out.append({"name": p.name, "kind": kind, "on": on, "size": total})
        return sorted(out, key=lambda m: (m["kind"], m["name"].lower()))

    @staticmethod
    def _beam_name(name, kind):
        name = name or ""
        if kind not in Minecraft.WHERE or not beammp.FILE.match(name):
            raise Problem("Use plain letters, numbers, spaces, dots and dashes in the name.")
        if kind == "mod" and not name.lower().endswith(".zip"):
            raise Problem("Mods for BeamNG are .zip files.")
        return name

    def mod_target(self, user, sid, name, kind=""):
        if self._get(user, sid)["game"] != "BeamMP":
            return super().mod_target(user, sid, name)
        self._beam_name(name, kind)
        if kind == "plugin" and not name.lower().endswith((".zip", ".lua")):
            raise Problem("A plugin is a .zip file, or one .lua file.")

    def mod_added(self, user, sid, name, tmp, kind=""):
        if self._get(user, sid)["game"] != "BeamMP":
            return super().mod_added(user, sid, name, tmp)
        self.mod_target(user, sid, name, kind)
        if kind == "plugin" and name.lower().endswith(".lua"):
            new = self._beam_scratch(sid)
            self._bring(tmp, new / name)
            self._beam_plugin(sid, name[:-4], new)
        else:
            try:
                with zipfile.ZipFile(tmp) as z:
                    self._check_zip(z)
                    inside = [i.filename for i in z.infolist() if not i.is_dir()]
                    # Some come as a whole Resources folder, with mods and plugins together.
                    both = [n.split("Resources/", 1)[0] for n in inside if re.search(r"(^|/)Resources/(Client/[^/]+\.zip|Server/[^/]+/.+)$", n)]
                    if both:
                        self._beam_unpack_both(sid, z, min(both, key=len) + "Resources/", inside)
                    elif kind == "plugin":
                        self._beam_unpack(sid, z, inside, name[:-4])
            except zipfile.BadZipFile:
                raise Problem("That isn't a zip file that can be read.")
            if kind == "mod" and not both:
                with self._within(sid, "Resources", "Off", "Client") as off, self._within(sid, "Resources", "Client") as d:
                    (off / name).unlink(missing_ok=True)
                    self._bring(tmp, d / name)
        self._changed(sid)

    def _beam_scratch(self, sid):
        new = self.dir / str(sid) / "plugin.new"
        shutil.rmtree(new, ignore_errors=True)
        new.mkdir()
        return new

    def _beam_unpack(self, sid, z, inside, name):
        """One plugin. Its .lua files may be loose in the zip or in a folder of their own."""
        lua = sorted((n for n in inside if n.lower().endswith(".lua")), key=lambda n: (n.count("/"), n))
        if not lua:
            raise Problem("There is no .lua file in that zip, so it isn't a server plugin. Mods with cars or maps go under Mods.")
        top = lua[0].rpartition("/")[0]
        self._beam_take(sid, z, [n for n in inside if not top or n.startswith(top + "/")], top + "/" if top else "", top.rpartition("/")[2] or name)

    def _beam_take(self, sid, z, names, cut, name):
        new = self._beam_scratch(sid)
        for n in names:
            target = new / n[len(cut):]
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(n) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
        self._beam_plugin(sid, name, new)

    def _beam_unpack_both(self, sid, z, base, inside):
        plugins = {}
        for n in inside:
            parts = n[len(base):].split("/") if n.startswith(base) else []
            if len(parts) == 2 and parts[0] == "Client" and parts[1].lower().endswith(".zip"):
                name = self._beam_name(parts[1], "mod")
                new = self._beam_scratch(sid)
                with z.open(n) as src, open(new / name, "wb") as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
                with self._within(sid, "Resources", "Client") as d:
                    os.replace(new / name, d / name)
                new.rmdir()
            elif len(parts) > 2 and parts[0] == "Server":
                plugins.setdefault(parts[1], []).append(n)
        for name, names in plugins.items():
            self._beam_take(sid, z, names, f"{base}Server/{name}/", name)

    def _beam_plugin(self, sid, name, new):
        """Put a new plugin in place of one by the same name."""
        self._beam_name(name, "plugin")
        for off in ((), ("Off",)):
            with self._within(sid, "Resources", *off, "Server") as d:
                self._beam_drop(d / name)
        with self._within(sid, "Resources", "Server") as d:
            os.rename(new, d / name)

    @staticmethod
    def _beam_drop(p):
        if p.is_symlink() or p.is_file():
            p.unlink()
        elif p.is_dir():
            shutil.rmtree(p)
        else:
            return False
        return True

    def mod_toggle(self, user, sid, name, on, kind=""):
        if self._get(user, sid)["game"] != "BeamMP":
            return super().mod_toggle(user, sid, name, on)
        self._beam_name(name, kind)
        with self._within(sid, "Resources", self.WHERE[kind]) as here, self._within(sid, "Resources", "Off", self.WHERE[kind]) as off:
            src, dst = (off, here) if on else (here, off)
            if not os.path.lexists(src / name):
                if os.path.lexists(dst / name):
                    return
                raise Problem("That's gone.", 404)
            self._beam_drop(dst / name)
            os.rename(src / name, dst / name)
        self._changed(sid)

    def mod_remove(self, user, sid, name, kind=""):
        if self._get(user, sid)["game"] != "BeamMP":
            return super().mod_remove(user, sid, name)
        self._beam_name(name, kind)
        with self._within(sid, "Resources", self.WHERE[kind]) as here, self._within(sid, "Resources", "Off", self.WHERE[kind]) as off:
            gone = [self._beam_drop(here / name), self._beam_drop(off / name)]
        if not any(gone):
            raise Problem("That's gone.", 404)
        self._changed(sid)
