"""Real Minecraft servers on an installed Kuraboshi.

The rules (who may do what, mods, backups) are the game hosting ones. What is
different here is that the servers are real: installer/kuraboshi-game runs each
one shut in with only its own folder, and the helper starts and stops them.

A server's folder can hold anything a mod puts there, links included. So
nothing here ever follows a link out of it.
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

from . import mcfiles
from .core import Problem
from .hosting import GAME, MAX_SERVERS_EACH, NAME_OK, SCHEMA, Hosting
from .system import SystemTrouble

SIZES = [(2, "A few friends, no mods"), (4, "A few mods"), (6, "Most modpacks"), (8, "Bigger modpacks"), (12, "Big modpacks"), (16, "Very big modpacks"), (24, "Lots of players and mods")]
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
        self.pings, self.cpu, self.ports = {}, {}, {}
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
        self.ports[server["id"]] = server["port"]
        self.pings.pop(server["id"], None)
        self.system.game("game-start", server["id"], server["size"], server["java"])
        self.states(fresh=True)

    def stop(self, sid):
        self.pings.pop(sid, None)
        if self.running(sid) or self.failed(sid):
            self.system.game("game-stop", sid)
            self.states(fresh=True)

    def status(self, sid, port):
        """Who is online, or None while it is still starting."""
        if not self.running(sid):
            return None
        at, got = self.pings.get(sid, (0, None))
        if time.monotonic() - at > 4:
            try:
                got = ping(port)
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

    def kick(self, sid, name):
        if not PLAYER.match(name or ""):
            raise Problem("That isn't a player's name.")
        self.command(sid, "kick " + name)

    def usage(self, sid):
        if not self.running(sid):
            return {"mem": 0.0, "cpu": 0}
        return {"mem": round(self._one(sid).get("memory", 0) / 1024**3, 1), "cpu": min(100, self.cpu.get(str(sid), 0))}


class Minecraft(Hosting):
    def __init__(self, core, runner=None):
        core.con.executescript(SCHEMA + "create table if not exists server_java(server_id integer primary key, java integer not null);")
        self.core = core
        self.runner = runner or Runner(core.system)
        self.machines_memory = lambda: 0      # what virtual machines use right now
        self.busy = {}       # one long job at a time for each server
        self._versions = (0, None)
        self.fetch_versions = mcfiles.available
        self.fetch_java = mcfiles.java_needed

    # ---- where things are: on the storage, so they are as safe as your files ----
    @property
    def dir(self):
        if not self.core.system.ready():
            raise Problem("The storage isn't available, so Minecraft servers can't run.", 503)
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
    def versions(self):
        at, got = self._versions
        if got is None or time.monotonic() - at > 6 * 3600:
            try:
                got = self.fetch_versions()
                self.core.set_setting("mc_versions", got)
            except (OSError, ValueError, KeyError):
                got = got or self.core.setting("mc_versions")
                if not got:
                    raise Problem("The list of Minecraft versions couldn't be loaded. Is the server connected to the internet?", 503)
            self._versions = (time.monotonic(), got)
        return got

    def games(self, user):
        v = self.versions()
        kinds = [k for k in mcfiles.KINDS if v.get(k)]
        return [{**GAME["Minecraft"], "flavors": kinds, "versions": v["Plain"], "by_flavor": v, "offered": True, "servers": 0}]

    def sizes(self, user):
        return [{"gb": gb, "fit": fit, "price": 0} for gb, fit in SIZES]

    def memory(self):
        rows = self._rows("select id, size from servers")
        total = max(0, int(self.core.system.memory_gb() - KEEP_FREE))
        yours = sum(r["size"] for r in rows)
        total = max(yours, total - self.machines_memory())
        return {"total": total, "sold": 0, "yours": yours, "left": max(0, total - yours), "in_use": 0}

    def _view(self, s, owner_ids=None):
        on, got = self.runner.running(s["id"]), self.runner.status(s["id"], s["port"])
        use = self.runner.usage(s["id"])
        who = self.core.user_by_id(s["user_id"])
        state = "running" if got else "starting" if on else "failed" if self.runner.failed(s["id"]) else "stopped"
        return {"id": s["id"], "name": s["name"], "game": "Minecraft", "flavor": s["flavor"], "version": s["version"], "size": s["size"], "port": s["port"],
                "address": None, "running": on, "state": state, "players": got["online"] if got else 0, "max_players": got["max"] if got else 0,
                "mem": use["mem"], "cpu": use["cpu"], "tint": GAME["Minecraft"]["tint"], "has_mods": s["flavor"] != "Plain", "price": 0,
                "restart_needed": bool(s["restart_needed"]), "who": who["name"] if who else "", "suspended": False,
                "auto_backup": bool(s["auto_backup"]), "keep": s["keep"]}

    def mine(self, user):
        everyone = user["level"] == "owner"
        return [self._view(s) for s in self._rows("select * from servers where ? or user_id=? order by id", int(everyone), user["id"])]

    # ---- making and running ----
    def create(self, user, name, game, size, flavor="", version="", eula=False):
        name = (name or "").strip()
        if not NAME_OK.match(name):
            raise Problem("Give the server a name of up to 40 characters.")
        if not eula:
            raise Problem("Minecraft's makers ask you to accept their EULA before running a server.")
        if size not in [gb for gb, _ in SIZES]:
            raise Problem("Pick one of the sizes.")
        flavor = flavor or "Plain"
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
            port = next(p for p in range(25565, 26000) if p not in used)
            sid = self.core.x("insert into servers(user_id,name,game,flavor,version,size,port,wanted,created) values(?,?,'Minecraft',?,?,?,?,1,?)",
                              user["id"], name, flavor, version, size, port, time.time()).lastrowid
            self.core.x("insert or replace into server_java values(?,?)", sid, java)
        folder = base / str(sid) / "server"
        folder.mkdir(parents=True, exist_ok=True)
        self._write_kind(sid, flavor, version)
        self._put(folder, "eula.txt", "eula=true\n")
        self._put_props(sid, {**FIRST, "motd": "".join(c for c in name if c.isprintable() and c != "\\") or "Minecraft"}, port)
        if flavor != "Plain":
            (folder / "mods").mkdir(exist_ok=True)
        self.core.log("minecraft", f"{user['name']} made the Minecraft server {name}.")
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
                    print(f"Minecraft server {s['id']} didn't start: {exc}", flush=True)

    def _forget(self, sid):
        with self._lock(sid):
            self.core.system.game("game-forget", sid)
            for r in self.core.q("select id from backups where server_id=?", sid):
                self._drop_backup(sid, r["id"])
            place = self.backup_path(sid, "x").parent
            if place.is_dir() and not any(place.iterdir()):
                place.rmdir()
            self.core.x("delete from server_java where server_id=?", sid)
            self.core.x("delete from servers where id=?", sid)

    def remove(self, user, sid):
        s = self._get(user, sid)
        self._forget(sid)
        self.core.log("minecraft", f"{user['name']} deleted the Minecraft server {s['name']}.")

    def forget_user(self, uid):
        for s in self._rows("select id from servers where user_id=?", uid):
            self._forget(s["id"])

    # ---- console ----
    def console(self, user, sid):
        s = self._get(user, sid)
        got = self.runner.status(sid, s["port"])
        return {"running": self.runner.running(sid), "state": self._view(s)["state"], "lines": self.runner.console(sid), "players": self.runner.players(sid),
                "online": got["online"] if got else 0, "usage": self.runner.usage(sid)}

    def player(self, user, sid, name, action):
        """Let someone in, or make them an operator."""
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
        self._get(user, sid)
        have = {**FIRST, **self._props(sid)}
        undo = lambda v: re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m[1], 16)), v).replace("\\:", ":").replace("\\=", "=")
        return {k: undo(have[k]) for k in PROPS}

    def set_props(self, user, sid, changes):
        s = self._get(user, sid)
        for k, v in changes.items():
            if k not in PROPS or not isinstance(v, str) or not PROPS[k](v):
                raise Problem("One of those settings isn't valid.")
        self._put_props(sid, changes, s["port"])
        self._changed(sid)
        return self.props(user, sid)

    def _mods_dir(self, user, sid):
        s = self._get(user, sid)
        if s["flavor"] == "Plain":
            raise Problem("This server doesn't take mods. Change its kind to Fabric or NeoForge first.", 409)
        d = self.folder(sid) / "mods"
        if d.is_symlink():
            raise Problem("This server's mods folder is a link to somewhere else, so it isn't used.", 409)
        d.mkdir(exist_ok=True)
        return s, d

    def set_kind(self, user, sid, flavor, version):
        s = self._get(user, sid)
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

    def _backup(self, sid, kind):
        with self._lock(sid):
            folder = self.folder(sid)
            on = self.runner.running(sid) and self.runner.status(sid, self._row(sid)["port"]) is not None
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
                        self._zip(folder, z)
                    os.replace(part, target)
                finally:
                    part.unlink(missing_ok=True)
            finally:
                if on:
                    self.runner.command(sid, "save-on")
            self.core.x("insert into backups values(?,?,?,?,?)", bid, sid, time.time(), kind, target.stat().st_size)
            return bid

    def _zip(self, folder, z):
        for root, dirs, files, at in os.fwalk(folder, follow_symlinks=False):
            rel = os.path.relpath(root, folder)
            if rel == ".":
                dirs[:] = [d for d in dirs if d not in self.SKIP]
                files = [f for f in files if f not in self.SKIP]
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
                if len(inside) == 1 and inside[0].is_dir() and inside[0].name != "world":      # zipped together with its folder
                    os.rename(inside[0], folder.with_name("server.in"))
                    new.rmdir()
                    os.rename(folder.with_name("server.in"), new)
                if (new / "level.dat").is_file():       # a world on its own goes where the server looks for it
                    os.rename(new, folder.with_name("server.in"))
                    new.mkdir()
                    os.rename(folder.with_name("server.in"), new / "world")
                # Only a world: the rest stays as it was. A whole server: just the program does.
                whole = (new / "server.properties").is_file()
                for p in list(folder.iterdir()):
                    if (p.name in self.SKIP or not whole) and p.name != "world" and not os.path.lexists(new / p.name):
                        os.rename(p, new / p.name)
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
        for s in self._rows("select id, keep, created from servers where auto_backup=1"):
            last = self.core.q("select max(at) m from backups where server_id=? and kind like 'Automatic%'", s["id"])[0]["m"] or s["created"]
            if now - last > 23 * 3600:
                try:
                    self._backup(s["id"], "Automatic")
                except (Problem, SystemTrouble, OSError) as exc:
                    self.core.log("minecraft", f"An automatic backup didn't work: {exc}")
                    self.core.x("insert into backups values(?,?,?,?,?)", "failed " + secrets.token_hex(6), s["id"], now, "Automatic, failed", 0)
                    continue
                self._prune(s["id"], s["keep"])
                made += 1
        return made

