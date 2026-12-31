"""Game hosting: games, game servers, mods, backups, customers.

Built on the same Core as Kuraboshi (accounts, sign-in, heat watch). The owner
runs the machine and adds customers. Everyone can make game servers; the
owner's are free, customers' have a monthly price. Taking payment is not
built yet, so prices are shown and added up but nobody is charged.

Each game is a recipe in recipes.json. How a game server actually runs is the
runner's job (see PretendRunner below), so the rules here don't care whether
the servers are real.
"""
import errno
import json
import os
import re
import secrets
import shutil
import time
import zipfile
from pathlib import Path

from .core import Problem

RECIPES = json.loads((Path(__file__).parent / "recipes.json").read_text(encoding="utf-8"))
GAME = {g["name"]: g for g in RECIPES}

# Sizes a server can be: memory in GB, who it suits, monthly price in dollars.
# The prices are placeholders until real pricing is decided.
SIZES = [(4, "A few friends", 6), (8, "Most servers", 12), (16, "Big modpacks", 24), (32, "Large communities", 48)]
PRICE = {gb: usd for gb, _, usd in SIZES}

MAX_SERVERS_EACH = 10
NAME_OK = re.compile(r"^[^\x00-\x1f<>]{1,40}$")
MOD_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._+()\[\]-]{0,120}\.jar$")

SCHEMA = """
create table if not exists servers(
  id integer primary key, user_id integer not null, name text not null,
  game text not null, flavor text not null default '', version text not null default '',
  size integer not null, port integer not null, wanted integer not null default 0,
  auto_backup integer not null default 1, keep integer not null default 7,
  restart_needed integer not null default 0, created real not null);
create table if not exists backups(
  id text primary key, server_id integer not null, at real not null,
  kind text not null, size integer not null);
create table if not exists game_off(game text primary key);
create table if not exists suspended(user_id integer primary key);
"""


class PretendRunner:
    """Stands in for real game servers. Nothing is downloaded or started; it
    keeps a made-up console, players and memory use for each "running" server
    so the rest of the system can be built and tried on any computer.

    The real runner will start each server in its own container on Linux and
    answer these same questions from the real thing.
    """
    name = "pretend"
    _names = ["BlockyBen", "moss_and_gears", "nightowl_k", "pixelfern"]

    def __init__(self):
        self.up = {}  # server id -> {since, log, joined, gone}

    @staticmethod
    def _stamp(t=None):
        return time.strftime("[%H:%M:%S]", time.localtime(t))

    def start(self, server):
        g = GAME[server["game"]]
        log = [f"{self._stamp()} Starting {server['game']}" + (f" ({server['flavor']} {server['version']})" if server["flavor"] else ""),
               f"{self._stamp()} Listening on port {server['port']}",
               f"{self._stamp()} Done. The server is ready."]
        self.up[server["id"]] = {"since": time.time(), "log": log, "joined": 0, "gone": set(),
                                 "max": g["players"], "size": server["size"]}

    def stop(self, sid):
        self.up.pop(sid, None)

    def running(self, sid):
        return sid in self.up

    def _tick(self, sid):
        """Made-up players arrive one by one, 20 seconds apart."""
        s = self.up[sid]
        due = min(len(self._names), s["max"], int((time.time() - s["since"]) // 20))
        while s["joined"] < due:
            s["log"].append(f"{self._stamp()} {self._names[s['joined']]} joined the game")
            s["joined"] += 1

    def players(self, sid):
        if sid not in self.up:
            return []
        self._tick(sid)
        s = self.up[sid]
        return [n for n in self._names[:s["joined"]] if n not in s["gone"]]

    def console(self, sid):
        if sid not in self.up:
            return []
        self._tick(sid)
        return self.up[sid]["log"][-200:]

    def command(self, sid, text):
        s = self.up[sid]
        s["log"].append("> " + text)
        word = text.split()[0].lower().lstrip("/")
        if word == "say":
            s["log"].append(f"{self._stamp()} [Server] {text[len(text.split()[0]):].strip()}")
        elif word == "list":
            names = self.players(sid)
            s["log"].append(f"{self._stamp()} There are {len(names)} of {s['max']} players online: {', '.join(names)}")
        else:
            s["log"].append(f"{self._stamp()} (practice mode: a real server would answer here)")

    def kick(self, sid, name):
        s = self.up[sid]
        if name in self.players(sid):
            s["gone"].add(name)
            s["log"].append(f"{self._stamp()} {name} was kicked by the owner")

    def usage(self, sid):
        """Memory in GB and processor in percent."""
        if sid not in self.up:
            return {"mem": 0.0, "cpu": 0}
        n = len(self.players(sid))
        size = self.up[sid]["size"]
        return {"mem": round(min(size * 0.95, size * (0.3 + 0.1 * n)), 1), "cpu": 6 + 9 * n}


def _folder_size(path):
    return sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(path) for f in fs)


class Hosting:
    def __init__(self, core, runner=None):
        self.core = core
        self.runner = runner or PretendRunner()
        self.dir = core.data / "servers"
        self.backup_dir = core.data / "server-backups"
        self.dir.mkdir(exist_ok=True)
        self.backup_dir.mkdir(exist_ok=True)
        core.con.executescript(SCHEMA)
        # Bring back what was running before a restart of the system.
        for s in self._rows("select * from servers where wanted=1"):
            if not self.is_suspended(s["user_id"]):
                self.runner.start(s)

    def folder(self, sid):
        return self.dir / str(sid)

    def backup_path(self, sid, bid):
        return self.backup_dir / str(sid) / (bid + ".zip")

    def _rows(self, sql, *args):
        return [dict(r) for r in self.core.q(sql, *args)]

    @staticmethod
    def _owner(user):
        return user["level"] == "owner"

    def _need_owner(self, user):
        if not self._owner(user):
            raise Problem("Only the owner can do that.", 403)

    # ---- games ----
    def off_games(self):
        return {r["game"] for r in self.core.q("select game from game_off")}

    def games(self, user):
        off = self.off_games()
        counts = {r["game"]: r["n"] for r in self.core.q("select game, count(*) n from servers group by game")}
        out = [dict(g, offered=g["name"] not in off, servers=counts.get(g["name"], 0)) for g in RECIPES]
        return out if self._owner(user) else [g for g in out if g["offered"]]

    def set_offered(self, user, game, on):
        self._need_owner(user)
        if game not in GAME:
            raise Problem("There's no game by that name.", 404)
        if on:
            self.core.x("delete from game_off where game=?", game)
        else:
            self.core.x("insert or ignore into game_off values(?)", game)

    # ---- memory: the thing that runs out ----
    def memory(self):
        owner_ids = {r["id"] for r in self.core.q("select id from users where level='owner'")}
        rows = self._rows("select id, user_id, size from servers")
        yours = sum(r["size"] for r in rows if r["user_id"] in owner_ids)
        sold = sum(r["size"] for r in rows if r["user_id"] not in owner_ids)
        total = self.core.system.sellable_gb
        in_use = round(sum(self.runner.usage(r["id"])["mem"] for r in rows), 1)
        return {"total": total, "sold": sold, "yours": yours, "left": total - sold - yours, "in_use": in_use}

    def sizes(self, user):
        free = self._owner(user)
        return [{"gb": gb, "fit": fit, "price": 0 if free else usd} for gb, fit, usd in SIZES]

    # ---- servers ----
    def is_suspended(self, uid):
        return bool(self.core.q("select 1 from suspended where user_id=?", uid))

    def _get(self, user, sid):
        rows = self._rows("select * from servers where id=?", sid)
        # Someone else's server looks the same as one that doesn't exist.
        if not rows or (rows[0]["user_id"] != user["id"] and not self._owner(user)):
            raise Problem("There's no server by that number.", 404)
        return rows[0]

    def _view(self, s, owner_ids=None):
        g = GAME[s["game"]]
        if owner_ids is None:
            owner_ids = {r["id"] for r in self.core.q("select id from users where level='owner'")}
        on = self.runner.running(s["id"])
        use = self.runner.usage(s["id"])
        who = self.core.user_by_id(s["user_id"])
        return {"id": s["id"], "name": s["name"], "game": s["game"], "flavor": s["flavor"], "version": s["version"],
                "size": s["size"], "port": s["port"], "address": f"{self.core.system.address}:{s['port']}",
                "running": on, "players": len(self.runner.players(s["id"])), "max_players": g["players"],
                "mem": use["mem"], "cpu": use["cpu"], "tint": g["tint"], "has_mods": bool(s["flavor"]) and s["flavor"] != "Plain",
                "price": 0 if s["user_id"] in owner_ids else PRICE[s["size"]], "restart_needed": bool(s["restart_needed"]),
                "who": who["name"] if who else "", "suspended": self.is_suspended(s["user_id"]),
                "auto_backup": bool(s["auto_backup"]), "keep": s["keep"]}

    def mine(self, user):
        return [self._view(s) for s in self._rows("select * from servers where user_id=? order by id", user["id"])]

    def detail(self, user, sid):
        return self._view(self._get(user, sid))

    def create(self, user, name, game, size, flavor="", version="", eula=True):
        if self.is_suspended(user["id"]):
            raise Problem("Your account is suspended. Ask the owner.", 403)
        name = (name or "").strip()
        if not NAME_OK.match(name):
            raise Problem("Give the server a name of up to 40 characters.")
        g = GAME.get(game)
        if not g or (game in self.off_games() and not self._owner(user)):
            raise Problem("That game isn't offered.", 404)
        if size not in PRICE:
            raise Problem("Pick one of the sizes.")
        if size < g["min_gb"]:
            raise Problem(f"{game} needs at least {g['min_gb']} GB.")
        if "flavors" in g:
            flavor = flavor or g["flavors"][0]
            version = version or g["versions"][0]
            if flavor not in g["flavors"] or version not in g["versions"]:
                raise Problem("Pick one of the kinds and versions listed.")
        else:
            flavor = version = ""
        with self.core.lock:
            if size > self.memory()["left"]:
                raise Problem("There isn't that much memory left on the machine. Try a smaller size.", 409)
            if self.core.q("select count(*) n from servers where user_id=?", user["id"])[0]["n"] >= MAX_SERVERS_EACH:
                raise Problem(f"That's the limit of {MAX_SERVERS_EACH} servers per account.", 409)
            used = {r["port"] for r in self.core.q("select port from servers")}
            port = g["port"]
            while port in used:
                port += 1
            sid = self.core.x("insert into servers(user_id,name,game,flavor,version,size,port,wanted,created) values(?,?,?,?,?,?,?,1,?)",
                              user["id"], name, game, flavor, version, size, port, time.time()).lastrowid
        folder = self.folder(sid)
        (folder / "world").mkdir(parents=True)
        (folder / "world" / "level.dat").write_text("practice world, made " + time.strftime("%Y-%m-%d %H:%M") + "\n")
        (folder / "server.properties").write_text(f"server-name={name}\nserver-port={port}\nmax-players={g['players']}\n")
        if flavor and flavor != "Plain":
            (folder / "mods").mkdir()
        s = self._get(user, sid)
        self.runner.start(s)
        return self._view(s)

    def power(self, user, sid, action):
        s = self._get(user, sid)
        if action not in ("start", "stop", "restart"):
            raise Problem("That isn't start, stop or restart.")
        if action != "stop" and self.is_suspended(s["user_id"]):
            raise Problem("This account is suspended, so its servers stay stopped.", 403)
        if action in ("stop", "restart"):
            self.runner.stop(sid)
        if action in ("start", "restart") and not self.runner.running(sid):
            self.runner.start(s)
        self.core.x("update servers set wanted=?, restart_needed=0 where id=?", int(action != "stop"), sid)
        return self.detail(user, sid)

    def remove(self, user, sid):
        """Delete a server for good, with its world and its backups."""
        s = self._get(user, sid)
        self.runner.stop(sid)
        shutil.rmtree(self.folder(sid), ignore_errors=True)
        shutil.rmtree(self.backup_dir / str(sid), ignore_errors=True)
        self.core.x("delete from backups where server_id=?", sid)
        self.core.x("delete from servers where id=?", sid)
        self.core.log("hosting", f"{user['name']} deleted the server {s['name']}.")

    # ---- console ----
    def console(self, user, sid):
        self._get(user, sid)
        return {"running": self.runner.running(sid), "lines": self.runner.console(sid), "players": self.runner.players(sid),
                "usage": self.runner.usage(sid)}

    def _running(self, user, sid):
        self._get(user, sid)
        if not self.runner.running(sid):
            raise Problem("The server is stopped.", 409)

    def command(self, user, sid, text):
        self._running(user, sid)
        text = (text or "").strip()
        if not text or len(text) > 300 or any(ord(c) < 32 for c in text):
            raise Problem("Type a command of up to 300 characters.")
        self.runner.command(sid, text)

    def kick(self, user, sid, name):
        self._running(user, sid)
        self.runner.kick(sid, name)

    # ---- mods (Minecraft with Fabric or NeoForge) ----
    def _mods_dir(self, user, sid):
        s = self._get(user, sid)
        if not s["flavor"] or s["flavor"] == "Plain":
            raise Problem("This server doesn't take mods. Change its kind to Fabric or NeoForge first.", 409)
        d = self.folder(sid) / "mods"
        d.mkdir(exist_ok=True)
        return s, d

    def _changed(self, sid):
        if self.runner.running(sid):
            self.core.x("update servers set restart_needed=1 where id=?", sid)

    def mods(self, user, sid):
        _, d = self._mods_dir(user, sid)
        out = []
        for p in sorted(d.iterdir(), key=lambda p: p.name.lower()):
            on = p.name.endswith(".jar")
            if on or p.name.endswith(".jar.disabled"):
                out.append({"name": p.name if on else p.name[:-9], "on": on, "size": p.stat().st_size})
        return out

    @staticmethod
    def _mod_name(name):
        if not MOD_OK.match(name or ""):
            raise Problem("Mod files end in .jar and use plain letters, numbers, spaces, dots and dashes.")
        return name

    def mod_target(self, user, sid, name):
        _, d = self._mods_dir(user, sid)
        return d / self._mod_name(name)

    def mod_added(self, user, sid, name, tmp):
        target = self.mod_target(user, sid, name)
        off = target.with_name(target.name + ".disabled")
        if off.exists():
            off.unlink()
        self._bring(tmp, target)
        self._changed(sid)

    @staticmethod
    def _bring(tmp, target):
        try:
            os.replace(tmp, target)
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
            part = target.with_name(f".kura-{secrets.token_hex(6)}")       # from one drive to another
            shutil.copyfile(tmp, part)
            os.replace(part, target)

    def mod_toggle(self, user, sid, name, on):
        _, d = self._mods_dir(user, sid)
        name = self._mod_name(name)
        a, b = d / name, d / (name + ".disabled")
        src, dst = (b, a) if on else (a, b)
        if not src.exists():
            if dst.exists():
                return
            raise Problem("That mod is gone.", 404)
        os.replace(src, dst)
        self._changed(sid)

    def mod_remove(self, user, sid, name):
        _, d = self._mods_dir(user, sid)
        name = self._mod_name(name)
        found = False
        for p in (d / name, d / (name + ".disabled")):
            if p.exists():
                p.unlink()
                found = True
        if not found:
            raise Problem("That mod is gone.", 404)
        self._changed(sid)

    def set_kind(self, user, sid, flavor, version):
        s = self._get(user, sid)
        g = GAME[s["game"]]
        if "flavors" not in g or flavor not in g["flavors"] or version not in g["versions"]:
            raise Problem("Pick one of the kinds and versions listed.")
        if (flavor, version) == (s["flavor"], s["version"]):
            return
        self.backup(user, sid, "Before changing kind or version")
        self.core.x("update servers set flavor=?, version=? where id=?", flavor, version, sid)
        self._changed(sid)

    # ---- backups: real zip files of the server's folder ----
    def backup(self, user, sid, kind="Made by you"):
        self._get(user, sid)
        return self._backup(sid, kind)

    def _backup(self, sid, kind):
        bid = secrets.token_hex(8)
        folder = self.folder(sid)
        out = self.backup_dir / str(sid)
        out.mkdir(exist_ok=True)
        with zipfile.ZipFile(out / (bid + ".zip"), "w", zipfile.ZIP_DEFLATED) as z:
            for root, _, files in os.walk(folder):
                for f in files:
                    full = Path(root) / f
                    z.write(full, full.relative_to(folder).as_posix())
        self.core.x("insert into backups values(?,?,?,?,?)", bid, sid, time.time(), kind, (out / (bid + ".zip")).stat().st_size)
        return bid

    def backups(self, user, sid):
        self._get(user, sid)
        return self._rows("select id, at, kind, size from backups where server_id=? order by at desc, rowid desc", sid)

    def _backup_row(self, user, sid, bid):
        self._get(user, sid)
        rows = self._rows("select * from backups where id=? and server_id=?", bid, sid)
        if not rows:
            raise Problem("That backup is gone.", 404)
        return rows[0]

    def backup_file(self, user, sid, bid):
        self._backup_row(user, sid, bid)
        return self.backup_path(sid, bid)

    def backup_delete(self, user, sid, bid):
        self._backup_row(user, sid, bid)
        self._drop_backup(sid, bid)

    def _drop_backup(self, sid, bid):
        p = self.backup_path(sid, bid)
        if p.exists():
            p.unlink()
        self.core.x("delete from backups where id=?", bid)

    def restore(self, user, sid, bid):
        """Put the server back as it was. The current state is backed up first,
        so a restore can itself be undone."""
        s = self._get(user, sid)
        self._backup_row(user, sid, bid)
        was_on = self.runner.running(sid)
        self.runner.stop(sid)
        self._backup(sid, "Before a restore")
        folder = self.folder(sid)
        shutil.rmtree(folder)
        folder.mkdir()
        with zipfile.ZipFile(self.backup_path(sid, bid)) as z:
            for info in z.infolist():
                target = (folder / info.filename).resolve()
                if os.path.commonpath([folder.resolve(), target]) != str(folder.resolve()):
                    raise Problem("That backup has a file path that isn't allowed.")
            z.extractall(folder)
        if was_on and not self.is_suspended(s["user_id"]):
            self.runner.start(s)
        self.core.x("update servers set restart_needed=0 where id=?", sid)

    def backup_settings(self, user, sid, auto, keep):
        self._get(user, sid)
        if not isinstance(keep, int) or not 3 <= keep <= 14:
            raise Problem("Keep between 3 and 14 automatic backups.")
        self.core.x("update servers set auto_backup=?, keep=? where id=?", int(bool(auto)), keep, sid)
        self._prune(sid, keep)

    def _prune(self, sid, keep):
        old = self._rows("select id from backups where server_id=? and kind='Automatic' order by at desc, rowid desc", sid)[keep:]
        for r in old:
            self._drop_backup(sid, r["id"])

    def run_due_backups(self, now=None):
        """Called every minute or so. Makes the daily automatic backup for each
        server that wants one and hasn't had one in the last 23 hours, from
        4:00 in the morning on."""
        now = now or time.time()
        if time.localtime(now).tm_hour < 4:
            return 0
        made = 0
        for s in self._rows("select id, keep from servers where auto_backup=1"):
            last = self.core.q("select max(at) m from backups where server_id=? and kind='Automatic'", s["id"])[0]["m"]
            if not last or now - last > 23 * 3600:
                self._backup(s["id"], "Automatic")
                self._prune(s["id"], s["keep"])
                made += 1
        return made

    # ---- the owner's pages ----
    def overview(self, user):
        self._need_owner(user)
        owner_ids = {r["id"] for r in self.core.q("select id from users where level='owner'")}
        every = [self._view(s, owner_ids) for s in self._rows("select * from servers order by id")]
        mem = self.memory()
        alerts = []
        if mem["left"] < max(PRICE):
            fits = [gb for gb in PRICE if gb <= mem["left"]]
            alerts.append({"title": "Memory is nearly sold out" if fits else "Memory is sold out",
                           "text": f"{mem['left']} GB left. " + (f"The biggest size that still fits is {max(fits)} GB." if fits else "No new server fits.")})
        busy = sorted((v for v in every if v["running"]), key=lambda v: -v["cpu"])[:8]
        return {"memory": mem, "servers": len(every), "running": sum(v["running"] for v in every),
                "customers": self.core.q("select count(*) n from users where level!='owner'")[0]["n"],
                "busy": busy, "alerts": alerts}

    def customers(self, user):
        self._need_owner(user)
        out = []
        for u in self.core.q("select * from users where level!='owner' order by id"):
            servers = [self._view(s) for s in self._rows("select * from servers where user_id=? order by id", u["id"])]
            out.append({"id": u["id"], "name": u["name"], "waiting": u["pw"] is None, "since": u["created"],
                        "suspended": self.is_suspended(u["id"]), "monthly": sum(v["price"] for v in servers), "servers": servers})
        return out

    def suspend(self, user, uid, on):
        self._need_owner(user)
        target = self.core.user_by_id(uid)
        if not target or target["level"] == "owner":
            raise Problem("There's no customer by that number.", 404)
        if on:
            self.core.x("insert or ignore into suspended values(?)", uid)
            for s in self._rows("select id from servers where user_id=?", uid):
                self.runner.stop(s["id"])
            self.core.log("hosting", f"{user['name']} suspended {target['name']}.")
        else:
            self.core.x("delete from suspended where user_id=?", uid)
            self.core.log("hosting", f"{user['name']} resumed {target['name']}.")

    def forget_user(self, uid):
        """When an account is removed, its servers go with it."""
        for s in self._rows("select id from servers where user_id=?", uid):
            self.runner.stop(s["id"])
            shutil.rmtree(self.folder(s["id"]), ignore_errors=True)
            shutil.rmtree(self.backup_dir / str(s["id"]), ignore_errors=True)
            self.core.x("delete from backups where server_id=?", s["id"])
        self.core.x("delete from servers where user_id=?", uid)
        self.core.x("delete from suspended where user_id=?", uid)
