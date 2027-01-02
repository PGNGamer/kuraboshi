"""Kuraboshi's rules: accounts, permission levels, drives, files, trash bin, heat.

Nothing in here knows about web pages. api.py turns web requests into calls on
the Core class below.
"""
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
from datetime import date
from pathlib import Path


# ---- Permission levels -------------------------------------------------------
# For each thing a person can do: what each level gets.
#   "y" always allowed, "n" never allowed, "on"/"off" a switch the owner can
#   change, starting in that position.
LEVELS = ["owner", "admin", "member", "guest"]
PERMS = [
    # key,       label,                                 owner admin  member guest  built yet?
    ("open",     "Open the drives picked for them",     "y", "y",   "y",   "y",   True),
    ("edit",     "Change files on drives set to Edit",  "y", "y",   "y",   "n",   True),
    ("restore",  "Restore files from the trash bin",    "y", "on",  "on",  "n",   True),
    ("share",    "Share a file with a link",            "y", "on",  "off", "off", False),
    ("devices",  "Add their own phones and computers",  "y", "on",  "on",  "off", True),
    ("minecraft", "Make and run game servers",          "y", "on",  "off", "off", True),
    ("machines", "Make and use virtual machines",       "y", "on",  "off", "off", True),
    ("health",   "See drive heat and health",           "y", "on",  "off", "off", True),
    ("system",   "See system specs and temperatures",   "y", "on",  "n",   "n",   True),
    ("empty",    "Empty the trash bin",                 "y", "on",  "n",   "n",   True),
    ("restart",  "Restart the server",                  "y", "on",  "n",   "n",   True),
    ("users",    "Add and remove users",                "y", "on",  "n",   "n",   True),
    ("heat",     "Change heat limits",                  "y", "on",  "n",   "n",   True),
    ("erase",    "Erase storage",                       "y", "n",   "n",   "n",   False),
]
PERM = {p[0]: dict(zip(LEVELS, p[2:6])) for p in PERMS}

from . import check, folderzip, push  # noqa: E402
from .problem import Problem  # noqa: E402

NONE, VIEW, EDIT = 0, 1, 2

# Where Windows puts what it deletes on a network drive, until Kuraboshi moves
# it to the trash bin. It sits in each drive, and nobody ever sees it.
NET_TRASH = ".kura-trash"
# A shared drive on another pool keeps its own trash and half-finished uploads, so
# nothing has to be copied from one pool to another.
OWN_STORE = ".kura-store"
HIDDEN = (NET_TRASH, OWN_STORE)
# Addresses that Tailscale gives out: someone coming in from outside the home.
AWAY = [ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48")]


def is_away(address):
    try:
        ip = ipaddress.ip_address(address or "")
    except ValueError:
        return False
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return any(ip in net for net in AWAY if net.version == ip.version)

DRIVES = [  # made on first start
    ("plex", "Plex", "Films and shows"),
    ("photos", "Photos", "Phone backups"),
    ("games", "Game servers", "World backups"),
    ("nokaze", "Kuraboshi", "Company files"),     # the key is from an earlier company name; files and shares hang on it
]

SCHEMA = """
create table if not exists users(
  id integer primary key, name text unique collate nocase not null,
  level text not null, pw text, code text, code_until real,
  away integer not null default 1, created real not null);
create table if not exists access(
  user_id integer not null, drive text not null, mode integer not null,
  primary key(user_id, drive));
create table if not exists sessions(
  token text primary key, user_id integer not null, until real not null);
create table if not exists drives(
  key text primary key, name text not null, note text not null, pos integer not null);
create table if not exists trash(
  id text primary key, drive text not null, path text not null, name text not null,
  kind text not null, who text not null, at real not null,
  size integer not null, is_dir integer not null);
create table if not exists devices(
  id integer primary key, user_id integer not null, name text not null,
  token text unique not null, smb integer not null default 0,
  created real not null, seen real not null);
create table if not exists device_sessions(token text primary key, device_id integer not null);
create table if not exists photos(
  user_id integer not null, name text not null, size integer not null, path text not null,
  taken real not null, at real not null, primary key(user_id, name, size));
create table if not exists pushes(endpoint text primary key, user_id integer not null, created real not null);
create table if not exists alerts(id integer primary key autoincrement, at real not null, text text not null, user_id integer);
create table if not exists settings(key text primary key, value text not null);
create table if not exists events(
  id integer primary key, at real not null, kind text not null, text text not null);
"""

DEFAULTS = {"keep_days": 30, "heat_limit": 55}
LIMITS = {"keep_days": (7, 90), "heat_limit": (45, 60)}
WARM_BELOW_LIMIT = 5      # the warning starts this many degrees below the limit
SESSION_DAYS = 30
CODE_DAYS = 7
MIN_PASSWORD = 10
NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,31}$")
BAD_CHARS = set('<>:"|?*\\/')
CODE_LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no look-alikes such as O and 0


def make_code():
    code = "".join(secrets.choice(CODE_LETTERS) for _ in range(8))
    return code[:4] + "-" + code[4:]


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def hash_password(pw):
    salt = os.urandom(16)
    key = hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${key.hex()}"


def check_password(pw, stored):
    try:
        _, salt, key = stored.split("$")
        got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1, dklen=32)
    except (ValueError, AttributeError):
        return False
    return hmac.compare_digest(got.hex(), key)


def _size(path):
    if path.is_file():
        return path.stat().st_size
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


class Core:
    def __init__(self, data_dir, system):
        self.system = system
        self.data = Path(data_dir)          # accounts and settings
        self.data.mkdir(parents=True, exist_ok=True)
        self.store = Path(system.store(self.data))  # everyone's files
        self.drive_dir = self.store / "drives"
        self.trash_dir = self.store / "trash"
        self.tmp_dir = self.store / "incoming"
        self.lock = threading.RLock()
        self.con = sqlite3.connect(self.data / "kuraboshi.db", check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.con.execute("pragma synchronous=extra")      # nothing saved is lost in a power cut
        self.con.executescript(SCHEMA)
        # A power cut during the very first start could leave one out, so look for each.
        there = {r["key"] for r in self.q("select key from drives")}
        for i, (key, name, note) in enumerate(DRIVES):
            if key not in there:
                self.x("insert into drives values(?,?,?,?)", key, name, note, i)
        # A server from before the company's new name gets the new label. Nothing else about the drive changes.
        if not self.q("select 1 from drives where lower(name)='kuraboshi'"):
            self.x("update drives set name='Kuraboshi' where key='nokaze' and name='Nokaze'")
        self.heat_stage = "ok"
        self.hot_count = 0
        self.told, self.phone, self.phone_tried = {}, {"state": "away-off"}, 0
        self.silent = set()      # drives that stopped reporting a temperature
        self.pool_health = None
        self.fast_state = None
        self.other_pools = {}
        self.setup_code = None   # when set, the first owner has to know it
        self.sizes = {}
        self.shares_for = None
        self.shares_due = True   # network drives need to be told who may open what
        self.fails = {}  # name -> (count, locked until)
        self.prepare_storage()
        self.purge()

    def prepare_storage(self):
        """Make the folders, once the storage is really there."""
        if not self.system.ready():
            return False
        for d in (self.drive_dir, self.trash_dir, self.tmp_dir):
            d.mkdir(parents=True, exist_ok=True)
        self._old_parts(self.tmp_dir)
        # After a new install, the shared drives that people added are found again.
        for key, d in self.system.pools()["drives"].items():
            if not self.q("select 1 from drives where key=?", key):
                self.x("insert into drives values(?,?,?,?)", key, d.get("name") or key, "", self._last_pos() + 1)
        for row in self.q("select key from drives"):
            (self.drive_dir / row["key"]).mkdir(exist_ok=True)
            half = self.drive_dir / row["key"] / OWN_STORE / "incoming"
            if self.drive_here(row["key"]) and half.is_dir():
                self._old_parts(half)
        return True

    def _old_parts(self, folder):
        """Unfinished uploads can go on for a week. What can't be continued goes right away."""
        for left in folder.iterdir():
            if left.is_file() and (not left.name.startswith("part-") or time.time() - left.stat().st_mtime > 7 * 86400):
                left.unlink()

    def need_storage(self):
        if not self.system.ready():
            raise Problem("The storage isn't available. The owner can check it on the Storage page.", 503)

    # ---- small database helpers ----
    def q(self, sql, *args):
        with self.lock:
            return self.con.execute(sql, args).fetchall()

    def x(self, sql, *args):
        with self.lock:
            cur = self.con.execute(sql, args)
            self.con.commit()
            return cur

    def setting(self, key):
        row = self.q("select value from settings where key=?", key)
        return json.loads(row[0]["value"]) if row else DEFAULTS.get(key)

    def set_setting(self, key, value):
        if key in LIMITS:
            lo, hi = LIMITS[key]
            if not isinstance(value, int) or isinstance(value, bool) or not lo <= value <= hi:
                raise Problem(f"That has to be a whole number from {lo} to {hi}.")
        self.x("insert into settings values(?,?) on conflict(key) do update set value=excluded.value",
               key, json.dumps(value))

    def log(self, kind, text):
        self.x("insert into events(at,kind,text) values(?,?,?)", time.time(), kind, text)

    def alert(self, text, often=None, wait=0):
        """Something people should hear about on their phones. What can go up and down
        all day (often) is told at most once an hour. wait: seconds to give the messages
        to get out, before the server turns off."""
        self.log("heat", text)
        now = time.time()
        if often and now - self.told.get(often, 0) < 3600:
            return
        self.told[often] = now
        self.x("insert into alerts(at,text) values(?,?)", now, text)
        self.x("delete from alerts where id not in (select id from alerts order by id desc limit 200)")
        who = {u["id"] for u in self.q("select id from users") if self.can(self.user_by_id(u["id"]), "health")}
        self._push(who, wait)

    def _push(self, who, wait=0):
        ends = [r["endpoint"] for r in self.q("select * from pushes") if r["user_id"] in who]
        if ends:
            t = threading.Thread(target=push.send, args=(self.data / "push.pem", ends, lambda e: self.x("delete from pushes where endpoint=?", e)), daemon=True)
            t.start()
            if wait:
                t.join(wait)

    def alerts(self, user, after):
        """What was told since the last look. The first look only learns where to start."""
        last = self.q("select coalesce(max(id), 0) n from alerts")[0]["n"]
        if after < 0 or after > last:
            return {"last": last, "items": []}
        see = self.can(user, "health")
        rows = self.q("select * from alerts where id>? order by id desc limit 10", after)
        return {"last": last, "items": [{"id": r["id"], "at": r["at"], "text": r["text"]} for r in reversed(rows)
                                        if r["user_id"] == user["id"] or (see and r["user_id"] is None)]}

    def push_add(self, user, endpoint):
        self.need(user, "health")
        push.check(endpoint)
        if self.q("select count(*) n from pushes where user_id=?", user["id"])[0]["n"] >= 20:
            self.x("delete from pushes where endpoint=(select endpoint from pushes where user_id=? order by created limit 1)", user["id"])
        self.x("insert or replace into pushes values(?,?,?)", endpoint, user["id"], time.time())

    def alert_test(self, user):
        self.need(user, "health")
        self.x("insert into alerts(at,text,user_id) values(?,?,?)", time.time(), "This is a test. Alerts work on this phone.", user["id"])
        self._push({user["id"]})

    # ---- photos from phones ----
    def photo_plan(self, user, label, items):
        """Where each photo goes, or None when it is already here. Known by its name and
        size, so nothing comes twice, and what you deleted here doesn't come back."""
        root = self._root(user, "photos", EDIT)
        label = re.sub(r'[\x00-\x1f/\\\\<>:"|?*]', "", label or "").strip(" .")[:40] or "Phone"
        out, picked = [], set()
        for item in items[:500]:
            name = re.sub(r'[\x00-\x1f/\\\\<>:"|?*]', "_", item["name"]).strip(" .")[-120:] or "photo"
            size, taken = int(item["size"]), float(item.get("taken") or time.time())
            if self.q("select 1 from photos where user_id=? and name=? and size=?", user["id"], item["name"], size):
                out.append(None)
                continue
            if not 0 < taken < time.time() + 86400:
                taken = time.time()
            folder, (stem, ext), n = f"{label}/{time.strftime('%Y-%m', time.localtime(taken))}", os.path.splitext(name), 1
            while True:
                path = f"{folder}/{stem}{f' ({n})' if n > 1 else ''}{ext}"
                full = self._find(root, path)
                if path not in picked and (not full.exists() or (full.is_file() and full.stat().st_size == size)):
                    break
                n += 1
            picked.add(path)
            if full.is_file():      # it arrived, but the phone was cut off before it could say so
                self._photo_here(user, item["name"], size, path, taken)
                path = None
            out.append(path)
        return {"paths": out, "warm": self.heat_stage in ("warm", "hot")}

    def _photo_here(self, user, name, size, path, taken):
        self.x("insert or ignore into photos values(?,?,?,?,?,?)", user["id"], name, size, path, taken, time.time())

    def photo_done(self, user, name, size, path, taken):
        full = self._find(self._root(user, "photos", EDIT), path)
        if not full.is_file() or full.stat().st_size != size:
            raise Problem("That photo didn't arrive completely.", 409)
        self._photo_here(user, name, size, path, float(taken or time.time()))

    def photos(self, user):
        one = self.q("select count(*) n, max(at) at from photos where user_id=?", user["id"])[0]
        latest = []
        if self.system.ready() and self.drive_here("photos") and self.access(user, "photos"):
            for r in self.q("select path from photos where user_id=? order by taken desc limit 40", user["id"]):
                if len(latest) < 5 and r["path"].lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".heic")) and (self.drive_dir / "photos" / r["path"]).is_file():
                    latest.append(r["path"])
        return {"count": one["n"], "last": one["at"], "latest": latest, "may": self.access(user, "photos") == EDIT}

    # ---- an address iPhones trust ----
    def keep_public_cert(self, now=False):
        """Run regularly. Through Tailscale the server gets a certificate that phones trust
        without asking. Without one an iPhone allows neither the Home Screen app nor alerts."""
        away = self.system.remote(age=90)["away"]
        if away["state"] != "on":
            self.phone = {"state": "away-off"}
        elif now or time.time() - self.phone_tried > (12 * 3600 if self.phone["state"] == "ready" else 1800):
            self.phone_tried = time.time()
            self.phone = self.system.public_cert()
        return self.phone

    # ---- accounts ----
    def needs_setup(self):
        return not self.q("select 1 from users limit 1")

    def _check_name(self, name):
        name = (name or "").strip()
        if not NAME_OK.match(name):
            raise Problem("Names can use letters, numbers, spaces, dots, dashes and underscores, up to 32 characters.")
        return name

    def _check_pw(self, pw):
        if not isinstance(pw, str) or len(pw) < MIN_PASSWORD:
            raise Problem(f"The password needs at least {MIN_PASSWORD} characters.")
        if len(pw) > 200:
            raise Problem("That password is too long.")

    def setup(self, name, pw, code=""):
        """Make the owner. Only works once, on a fresh system. On a real server
        it also needs the code shown on the server's own screen, so nobody else
        on the network can get there first."""
        with self.lock:
            if not self.needs_setup():
                raise Problem("This server is already set up.", 403)
            if self.setup_code:
                if self._locked("\0setup"):
                    raise Problem("Too many wrong tries. Wait a minute and try again.", 429)
                given = (code or "").replace("-", "").replace(" ", "").upper()
                if not hmac.compare_digest(given.encode(), self.setup_code.replace("-", "").encode()):
                    self._fail("\0setup")
                    raise Problem("That setup code doesn't match the one on the server's screen.", 401)
            name = self._check_name(name)
            self._check_pw(pw)
            self.x("insert into users(name,level,pw,created) values(?,?,?,?)",
                   name, "owner", hash_password(pw), time.time())
        self.setup_code = None
        return self.user_by_name(name)

    def user_by_name(self, name):
        rows = self.q("select * from users where name=?", (name or "").strip())
        return dict(rows[0]) if rows else None

    def user_by_id(self, uid):
        rows = self.q("select * from users where id=?", uid)
        return dict(rows[0]) if rows else None

    def _locked(self, name):
        count, until = self.fails.get(name.lower(), (0, 0))
        return until > time.time()

    def _fail(self, name):
        count, _ = self.fails.get(name.lower(), (0, 0))
        count += 1
        # After 5 wrong tries, wait a minute before the next one.
        self.fails[name.lower()] = (count, time.time() + 60 if count >= 5 else 0)

    def login(self, name, pw):
        name = (name or "").strip()
        if self._locked(name):
            raise Problem("Too many wrong tries. Wait a minute and try again.", 429)
        user = self.user_by_name(name)
        # Check a password even for unknown names, so both cases take the same time.
        ok = check_password(pw or "", user["pw"] if user and user["pw"] else hash_password("x"))
        if not (user and user["pw"] and ok):
            self._fail(name)
            raise Problem("Wrong name or password.", 401)
        self.fails.pop(name.lower(), None)
        return self._new_session(user["id"])

    def _new_session(self, uid):
        token = secrets.token_urlsafe(32)
        self.x("insert into sessions values(?,?,?)", _sha(token), uid, time.time() + SESSION_DAYS * 86400)
        return token

    def user_for_token(self, token):
        if not token:
            return None
        rows = self.q("select user_id from sessions where token=? and until>?", _sha(token), time.time())
        return self.user_by_id(rows[0]["user_id"]) if rows else None

    def logout(self, token):
        if token:
            self.x("delete from sessions where token=?", _sha(token))

    def claim(self, name, code, pw):
        """A new user sets their own password with the one-time code."""
        name = (name or "").strip()
        if self._locked(name):
            raise Problem("Too many wrong tries. Wait a minute and try again.", 429)
        user = self.user_by_name(name)
        code = (code or "").replace("-", "").replace(" ", "").upper()
        good = (user and user["code"] and user["code_until"] > time.time()
                and hmac.compare_digest(user["code"], _sha(code)))
        if not good:
            self._fail(name)
            raise Problem("That name and code don't match, or the code has run out.", 401)
        self._check_pw(pw)
        self.x("update users set pw=?, code=null, code_until=null where id=?", hash_password(pw), user["id"])
        self.fails.pop(name.lower(), None)
        return self._new_session(user["id"])

    # ---- permission levels ----
    def switches(self):
        return self.setting("levels") or {}

    def can(self, user, perm):
        cell = PERM[perm][user["level"]]
        if cell in ("y", "n"):
            return cell == "y"
        saved = self.switches().get(perm, {}).get(user["level"])
        return saved if isinstance(saved, bool) else cell == "on"

    def need(self, user, perm):
        if not self.can(user, perm):
            raise Problem("Your permission level doesn't allow that.", 403)

    def levels_table(self):
        saved = self.switches()
        rows = []
        for key, label, *cells, built in PERMS:
            row = {"key": key, "label": label, "built": built, "cells": {}}
            for level, cell in zip(LEVELS, cells):
                if cell in ("y", "n"):
                    row["cells"][level] = {"fixed": cell == "y"}
                else:
                    on = saved.get(key, {}).get(level)
                    row["cells"][level] = {"on": on if isinstance(on, bool) else cell == "on"}
            rows.append(row)
        return rows

    def set_switch(self, perm, level, on):
        if perm not in PERM or level not in LEVELS or PERM[perm][level] in ("y", "n"):
            raise Problem("That one can't be changed.")
        saved = self.switches()
        saved.setdefault(perm, {})[level] = bool(on)
        self.set_setting("levels", saved)
        self.sync_shares()

    def reset_switches(self):
        self.set_setting("levels", {})
        self.sync_shares()

    def my_perms(self, user):
        return {key: self.can(user, key) for key in PERM}

    # ---- users and drive access ----
    def drives(self):
        return [dict(r) for r in self.q("select key,name,note from drives order by pos")]

    def access(self, user, drive):
        """0 none, 1 view, 2 edit: what this person may do on this drive."""
        if user["level"] in ("owner", "admin"):
            return EDIT
        rows = self.q("select mode from access where user_id=? and drive=?", user["id"], drive)
        mode = rows[0]["mode"] if rows else NONE
        if not self.can(user, "edit"):  # guests can only ever view
            mode = min(mode, VIEW)
        return mode

    def _may_manage(self, actor, level):
        """Only the owner handles admins. Nobody handles the owner."""
        if level == "owner":
            raise Problem("There is one owner, and nobody can change or remove them.", 403)
        if level == "admin" and actor["level"] != "owner":
            raise Problem("Only the owner can add, change or remove admins.", 403)
        if level not in LEVELS:
            raise Problem("Pick a level: admin, member or guest.")

    def _set_access(self, uid, access):
        keys = {d["key"] for d in self.drives()}
        self.x("delete from access where user_id=?", uid)
        for drive, mode in (access or {}).items():
            if drive not in keys or mode not in (NONE, VIEW, EDIT):
                raise Problem("That drive access setting isn't valid.")
            if mode:
                self.x("insert into access values(?,?,?)", uid, drive, mode)

    def _new_code(self, uid):
        code = make_code().replace("-", "")
        self.x("update users set code=?, code_until=? where id=?", _sha(code), time.time() + CODE_DAYS * 86400, uid)
        return code[:4] + "-" + code[4:]

    def add_user(self, actor, name, level, access, away=True):
        self.need(actor, "users")
        self._may_manage(actor, level)
        name = self._check_name(name)
        with self.lock:
            if self.user_by_name(name):
                raise Problem("Someone already has that name.")
            uid = self.x("insert into users(name,level,away,created) values(?,?,?,?)",
                         name, level, int(bool(away)), time.time()).lastrowid
            self._set_access(uid, access)
        self.log("users", f"{actor['name']} added {name} as {level}.")
        return {"id": uid, "code": self._new_code(uid)}

    def update_user(self, actor, uid, level, access, away):
        self.need(actor, "users")
        target = self.user_by_id(uid)
        if not target:
            raise Problem("That user is gone.", 404)
        self._may_manage(actor, target["level"])
        self._may_manage(actor, level)
        with self.lock:
            self.x("update users set level=?, away=? where id=?", level, int(bool(away)), uid)
            self._set_access(uid, access)
        self.log("users", f"{actor['name']} changed {target['name']}.")
        self.sync_shares()

    def new_code(self, actor, uid):
        """A fresh one-time code, for a new user or a forgotten password."""
        self.need(actor, "users")
        target = self.user_by_id(uid)
        if not target:
            raise Problem("That user is gone.", 404)
        self._may_manage(actor, target["level"])
        self.x("delete from sessions where user_id=?", uid)
        self.x("delete from devices where user_id=?", uid)
        self.sync_shares()
        return self._new_code(uid)

    def remove_user(self, actor, uid):
        self.need(actor, "users")
        target = self.user_by_id(uid)
        if not target:
            raise Problem("That user is gone.", 404)
        self._may_manage(actor, target["level"])
        with self.lock:
            self.x("delete from sessions where user_id=?", uid)
            self.x("delete from access where user_id=?", uid)
            self.x("delete from devices where user_id=?", uid)
            self.x("delete from photos where user_id=?", uid)
            self.x("delete from pushes where user_id=?", uid)
            self.x("delete from users where id=?", uid)
        self.log("users", f"{actor['name']} removed {target['name']}.")
        self.sync_shares()

    def list_users(self, actor):
        self.need(actor, "users")
        out = []
        for u in self.q("select * from users order by id"):
            acc = {r["drive"]: r["mode"] for r in self.q("select drive,mode from access where user_id=?", u["id"])}
            out.append({"id": u["id"], "name": u["name"], "level": u["level"], "away": bool(u["away"]),
                        "waiting": u["pw"] is None, "access": acc})
        return out

    # ---- files ----
    def _root(self, user, drive, need):
        if not self.q("select 1 from drives where key=?", drive):
            raise Problem("There's no drive by that name.", 404)
        if self.access(user, drive) < need:
            raise Problem("You can't open that drive." if need == VIEW else "You can only view files on that drive.", 403)
        self.need_storage()
        self.need_drive(drive)
        return self.drive_dir / drive

    # ---- shared drives on other pools ----
    def drive_here(self, drive):
        """False while a shared drive is being moved, or while its pool isn't there."""
        p = self.system.pools(age=60)
        if p["move"].get("state") in ("working", "interrupted") and p["move"].get("key") == drive:
            return False
        return p["drives"].get(drive, {}).get("here", True)

    def need_drive(self, drive):
        if not self.drive_here(drive):
            moving = self.system.pools()["move"]
            raise Problem("This shared drive is being moved to another pool. It is back when that is done." if moving.get("key") == drive and moving.get("state") == "working"
                          else "The pool this shared drive is on isn't there right now. The owner can check it on the Storage page.", 503)

    def _own_store(self, drive, what):
        """Where a drive's trash and uploads go: on the same pool as its files."""
        if self.system.pools(age=60)["drives"].get(drive, {}).get("pool", "main") == "main":
            return self.trash_dir if what == "trash" else self.tmp_dir
        d = self.drive_dir / drive / OWN_STORE / what
        d.mkdir(parents=True, exist_ok=True)
        return d

    def tmp_for(self, drive):
        return self._own_store(drive, "incoming") / secrets.token_hex(8)

    def _in_trash(self, drive, tid):
        """An item stays in the bin it was put in, also when its drive has moved since."""
        own = self.drive_dir / drive / OWN_STORE / "trash" / tid
        return own if os.path.lexists(own) else self.trash_dir / tid

    @staticmethod
    def _parts(path):
        parts = [p for p in (path or "").replace("\\", "/").split("/") if p]
        for p in parts:
            if (p in (".", "..") or len(p) > 200 or p.endswith((" ", "."))
                    or any(c in BAD_CHARS or ord(c) < 32 for c in p)):
                raise Problem('Names can\'t end in a dot or space or use any of < > : " | ? * \\ /')
        if parts and parts[0].lower() in HIDDEN:
            raise Problem("That name is used by Kuraboshi itself.")
        return parts

    def _find(self, root, path):
        """The real place on disk for a path inside a drive. Never outside it."""
        full = root.joinpath(*self._parts(path))
        try:
            inside = os.path.commonpath([root.resolve(), full.resolve()]) == str(root.resolve())
        except ValueError:  # on Windows: a different disk letter
            inside = False
        if not inside:
            raise Problem("That path isn't inside the drive.", 403)
        return full

    def _drive_size(self, key):
        at, n = self.sizes.get(key, (0, None))
        if n is None or time.monotonic() - at >= self.system.size_ttl:
            n = _size(self.drive_dir / key)
            self.sizes[key] = (time.monotonic(), n)
        return n

    def drive_list(self, user):
        out = []
        if not self.system.ready():
            return out
        for d in self.drives():
            mode = self.access(user, d["key"])
            if mode:
                out.append({**d, "mode": mode, "away": not self.drive_here(d["key"]), "used": self._drive_size(d["key"]) if self.drive_here(d["key"]) else 0})
        return out

    def storage(self):
        if not self.system.ready():
            return None
        real = self.system.usage()
        if real:
            # The fast space is for worlds and machines, and a pool can be only for Kuraboshi Cloud.
            # Those don't count as room for files.
            for p in self.system.pools()["pools"]:
                if p["id"] not in ("main", "fast") and p.get("size") and not p.get("for"):
                    real = {"used": real["used"] + p["used"], "total": real["total"] + p["size"]}
            return real
        used = sum(_size(self.drive_dir / d["key"]) for d in self.drives()) + _size(self.trash_dir)
        return {"used": used, "total": self.system.capacity}

    def listing(self, user, drive, path):
        folder = self._find(self._root(user, drive, VIEW), path)
        if not folder.is_dir():
            raise Problem("That folder is gone.", 404)
        out = []
        for p in folder.iterdir():
            if p.name in HIDDEN:
                continue
            st = p.stat()
            out.append({"name": p.name, "dir": p.is_dir(), "size": 0 if p.is_dir() else st.st_size,
                        "changed": st.st_mtime})
        out.sort(key=lambda e: (not e["dir"], e["name"].lower()))
        return out

    def file_for_download(self, user, drive, path):
        full = self._find(self._root(user, drive, VIEW), path)
        if not full.is_file():
            raise Problem("That file is gone.", 404)
        return full

    def folder_for_download(self, user, drive, path):
        root = self._root(user, drive, VIEW)
        full = self._find(root, path)
        if full == root:
            raise Problem("Pick a folder in the drive.")
        if not full.is_dir():
            raise Problem("That folder is gone.", 404)
        return folderzip.pieces(full.resolve(), full.name, HIDDEN), full.name + ".zip"

    def new_folder(self, user, drive, path):
        full = self._find(self._root(user, drive, EDIT), path)
        if full == self.drive_dir / drive:
            raise Problem("The folder needs a name.")
        if full.exists():
            raise Problem("Something already has that name.")
        full.mkdir(parents=True)

    def upload_target(self, user, drive, path):
        """Check an upload before any bytes are taken. Returns where it will go."""
        root = self._root(user, drive, EDIT)
        full = self._find(root, path)
        if full == root:
            raise Problem("The file needs a name.")
        if full.is_dir():
            raise Problem("A folder already has that name.")
        return full

    def part_file(self, user, drive, path, total, stamp):
        """Where an unfinished upload waits. The same person sending the same file again
        gets the same place, so it goes on where it stopped."""
        self.upload_target(user, drive, path)
        if not 0 <= total < 1 << 50:
            raise Problem("That file is too big.")
        name = "part-" + _sha(json.dumps([user["id"], drive, path, total, stamp[:40]]))[:32]
        part = self._own_store(drive, "incoming") / name
        have = part.stat().st_size if part.is_file() else 0
        if have > total:
            part.unlink()
            have = 0
        if total - have > shutil.disk_usage(self.drive_dir / drive).free - 200_000_000:
            raise Problem("There isn't enough room for that file.", 507)
        return part, have

    def finish_upload(self, user, drive, path, tmp):
        """Put a fully received file in place. A file it replaces goes to the
        trash bin as an older copy, so nothing is lost."""
        full = self.upload_target(user, drive, path)
        with self.lock:
            if full.exists():
                self._to_trash(drive, full, "old", user["name"])
            full.parent.mkdir(parents=True, exist_ok=True)
            os.replace(tmp, full)

    # ---- trash bin ----
    def _rel(self, drive, full):
        return full.relative_to(self.drive_dir / drive).as_posix()

    def _to_trash(self, drive, full, kind, who):
        tid = secrets.token_hex(8)
        self.x("insert into trash values(?,?,?,?,?,?,?,?,?)", tid, drive, self._rel(drive, full),
               full.name, kind, who, time.time(), _size(full), int(full.is_dir()))
        shutil.move(str(full), str(self._own_store(drive, "trash") / tid))
        return tid

    def delete(self, user, drive, path):
        root = self._root(user, drive, EDIT)
        full = self._find(root, path)
        if full == root:
            raise Problem("A whole drive can't be deleted from here.")
        if not full.exists():
            raise Problem("That's already gone.", 404)
        with self.lock:
            return self._to_trash(drive, full, "deleted", user["name"])

    def collect_network_trash(self):
        """Move what was deleted over a network drive into the trash bin."""
        if not self.system.ready():
            return 0
        moved = 0
        for drive in self.drives():
            if not self.drive_here(drive["key"]):
                continue
            root = self.drive_dir / drive["key"]
            base = root / NET_TRASH
            if not base.is_dir():
                continue
            for who_dir in list(base.iterdir()):
                who = self._device_label(who_dir.name)
                for folder, _, files in os.walk(who_dir, topdown=False):
                    here = Path(folder)
                    for name in files:
                        full = here / name
                        if full.is_symlink():
                            full.unlink()
                            continue
                        name = re.sub(r"^Copy #\d+ of ", "", name)
                        rel = (here.relative_to(who_dir) / name).as_posix()
                        tid = secrets.token_hex(8)
                        size = full.stat().st_size
                        with self.lock:
                            os.replace(full, self._own_store(drive["key"], "trash") / tid)
                            self.x("insert into trash values(?,?,?,?,?,?,?,?,?)", tid, drive["key"], rel, name,
                                   "deleted", who, time.time(), size, 0)
                        moved += 1
                    try:
                        here.rmdir()
                    except OSError:
                        pass  # something was put there just now; next time
        return moved

    def trash_list(self, user):
        self.collect_network_trash()
        self.purge()
        keep = self.setting("keep_days")
        names = {d["key"]: d["name"] for d in self.drives()}
        out = []
        for r in self.q("select * from trash order by at desc"):
            if self.access(user, r["drive"]) < VIEW:
                continue
            left = keep - int((time.time() - r["at"]) // 86400)
            out.append({**dict(r), "drive_name": names.get(r["drive"], r["drive"]), "days_left": max(left, 0),
                        "is_dir": bool(r["is_dir"])})
        return out

    def restore(self, user, tid):
        self.need(user, "restore")
        rows = self.q("select * from trash where id=?", tid)
        if not rows:
            raise Problem("That's no longer in the trash bin.", 404)
        r = rows[0]
        root = self._root(user, r["drive"], EDIT)
        target = self._find(root, r["path"])
        stem, ext = (target.name, "") if r["is_dir"] else os.path.splitext(target.name)
        if r["kind"] == "old":
            # An older copy goes next to the current file. It never replaces it.
            day = time.strftime("%b %d", time.localtime(r["at"])).replace(" 0", " ")
            target = target.with_name(f"{stem} (older copy, {day}){ext}")
        n = 1
        while target.exists():
            n += 1
            label = f"older copy, {day}, {n}" if r["kind"] == "old" else f"restored {n}" if n > 2 else "restored"
            target = target.with_name(f"{stem} ({label}){ext}")
        with self.lock:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(self._in_trash(r["drive"], tid)), str(target))
            self.x("delete from trash where id=?", tid)
        return {"drive": r["drive"], "path": self._rel(r["drive"], target)}

    def _destroy(self, tid, drive):
        p = self._in_trash(drive, tid)
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
        elif p.exists():
            p.unlink()
        self.x("delete from trash where id=?", tid)

    def purge(self):
        """Remove what has been in the bin longer than the keep-for setting."""
        if not self.system.ready():
            return  # never forget an item whose file can't be seen right now
        cutoff = time.time() - self.setting("keep_days") * 86400
        for r in self.q("select id, drive from trash where at<?", cutoff):
            if self.drive_here(r["drive"]):
                self._destroy(r["id"], r["drive"])

    def empty_trash(self, user):
        self.need(user, "empty")
        self.need_storage()
        rows = [r for r in self.q("select id, drive from trash") if self.drive_here(r["drive"])]
        for r in rows:
            self._destroy(r["id"], r["drive"])
        self.log("trash", f"{user['name']} emptied the trash bin ({len(rows)} items).")
        return len(rows)

    # ---- finding out why it is slow ----
    def check_start(self, user):
        self.need(user, "health")
        if self.system.name == "pretend":
            raise Problem("Practice mode has no real drives to test.", 409)
        self.system.check()

    def check_result(self, user):
        self.need(user, "health")
        if self.system.name == "pretend":
            return {"state": "none"}
        found = self.system.check_result()
        if found.get("state") == "done":
            events = [dict(r) for r in self.q("select at,text from events where kind='heat' order by id desc limit 50")]
            found["words"] = check.words(found, self.system.disks(), events)
        return found

    # ---- drive heat ----
    @staticmethod
    def _heat_state(temp, limit):
        if temp is None:
            return "unknown"
        return "hot" if temp >= limit else "warm" if temp >= limit - WARM_BELOW_LIMIT else "ok"

    def health(self):
        limit = self.setting("heat_limit")
        disks = self.system.disks()
        for d in disks:
            d["limit"] = d.pop("own_limit", None) or limit
            d["state"] = self._heat_state(d["temp"], d["limit"])
        events = [dict(r) for r in self.q("select at,kind,text from events where kind='heat' order by id desc limit 20")]
        return {"disks": disks, "limit": limit, "pause_at": limit - WARM_BELOW_LIMIT, "stage": self.heat_stage,
                "events": events, "pool": self.system.pool()}

    def check_heat(self):
        """Run every few seconds. Acts once each time the stage changes."""
        limit = self.setting("heat_limit")
        disks = self.system.disks()
        for d in disks:  # say so when a drive goes quiet, rather than ignore it
            if d["temp"] is None and d["name"] not in self.silent:
                self.silent.add(d["name"])
                self.log("heat", f"{d['name']} isn't reporting a temperature, so its heat can't be watched.")
            elif d["temp"] is not None and d["name"] in self.silent:
                self.silent.discard(d["name"])
                self.log("heat", f"{d['name']} is reporting its temperature again.")
        known = [d for d in disks if d["temp"] is not None]
        if not known:
            self.heat_stage = "unknown"
            return self.heat_stage
        # M.2 drives are built to run warmer, so each is held to its own limit.
        for d in known:
            d["limit"] = d.get("own_limit") or limit
        top = max(known, key=lambda d: d["temp"] - d["limit"])
        limit = top["limit"]
        stage = self._heat_state(top["temp"], limit)
        if stage == "hot":
            self.hot_count += 1
            if self.hot_count < self.system.confirm:
                return self.heat_stage  # one odd reading shouldn't turn the server off
        else:
            self.hot_count = 0
        if stage == self.heat_stage:
            return stage
        before, self.heat_stage = self.heat_stage, stage
        if stage == "hot":
            self.alert(f"{top['name']} reached {top['temp']}°, at the {limit}° limit. Shutting down safely.", wait=6)
            self.system.shut_down(f"{top['name']} at {top['temp']}°")
        elif stage == "warm":
            self.alert(f"{top['name']} reached {top['temp']}°, the warning level.", often="warm")
        elif before != "unknown":
            self.alert("Drives are back below the warning level.", often="cool")
        return stage

    def check_pool(self):
        """Note it when the storage loses a drive or gets it back."""
        for p in self.system.pools()["pools"]:
            state = "missing" if p.get("missing") else p.get("health")
            before = self.other_pools.get(p["id"])
            if p["id"] != "main" and state != before:
                if state != "ONLINE":
                    self.alert(f"The pool {p['name']} has a problem ({state.lower()}). Open Storage to see more.")
                elif before:
                    self.alert(f"The pool {p['name']} is healthy again.")
                self.other_pools[p["id"]] = state
        health = self.system.pool().get("health")
        if health != self.pool_health:
            if health and health != "ONLINE":
                self.alert(f"The storage has a problem ({health.lower()}). Open Drives and heat to see which drive.")
            elif health and self.pool_health:
                self.alert("The storage is healthy again.")
            self.pool_health = health

    # ---- storage setup (real server only) ----
    def storage_setup(self, user):
        if user["level"] != "owner":
            raise Problem("Only the owner can see this page.", 403)
        if self.system.name == "pretend":
            raise Problem("Practice mode has no real drives to set up.", 404)
        fast = self.system.fast()       # first, because it notices when a drive changed
        return {"pool": self.system.pool(), "disks": self.system.all_disks(), "ready": self.system.ready(), "fast": fast, "pools": self.system.pools(),
                "drives": [{**d, "used": self._drive_size(d["key"]) if self.system.ready() and self.drive_here(d["key"]) else None, "own": d["key"] not in {k for k, _, _ in DRIVES}} for d in self.drives()]}

    def storage_create(self, user, layout, ids, confirm):
        found = self.storage_setup(user)
        if found["pool"]["state"] == "ready":
            raise Problem("The storage is already set up.", 409)
        if confirm != "ERASE":
            raise Problem("Type ERASE to confirm. Everything on the picked drives will be gone.")
        if layout not in ("single", "mirror", "pairs", "raidz1", "raidz2"):
            raise Problem("Pick one of the layouts.")
        by_id = {d["id"]: d for d in found["disks"]}
        if not ids or len(set(ids)) != len(ids) or any(i not in by_id for i in ids):
            raise Problem("Pick drives from the list.")
        bad = [by_id[i] for i in ids if by_id[i]["problem"]]
        if bad:
            raise Problem(f"{bad[0]['model']} can't be used: {bad[0]['problem']}")
        self.system.create_pool(layout, ids)
        self.prepare_storage()
        self.log("storage", f"{user['name']} set up the storage from {len(ids)} drives ({layout}).")

    def storage_use(self, user):
        if self.storage_setup(user)["pool"]["state"] != "found":
            raise Problem("There's no earlier Kuraboshi storage to use.", 409)
        self.system.use_pool()
        self.prepare_storage()
        self.log("storage", f"{user['name']} connected the storage from an earlier install.")

    # ---- more pools, and the shared drives on them ----
    def _last_pos(self):
        return self.q("select coalesce(max(pos), 0) p from drives")[0]["p"]

    def _name(self, name):
        name = " ".join((name or "").split())
        if not 1 <= len(name) <= 30 or not all(c.isalnum() or c in " -_&'.()" for c in name):
            raise Problem("Use a name of up to 30 letters, numbers, spaces and dashes.")
        return name

    def _pool(self, found, pool):
        p = next((p for p in found["pools"]["pools"] if p["id"] == pool), None)
        if not p or p.get("missing"):
            raise Problem("That pool isn't there right now.", 409)
        if p.get("for"):
            raise Problem("That pool is only for Kuraboshi Cloud.", 409)
        return p

    def pool_create(self, user, name, layout, ids, confirm, cloud=False):
        found, name = self.storage_setup(user), self._name(name)
        if not found["ready"]:
            raise Problem("Set up the main storage first.", 409)
        if any(p["name"].lower() == name.lower() for p in found["pools"]["pools"]):
            raise Problem("There is already a pool by that name.")
        if confirm != "ERASE":
            raise Problem("Type ERASE to confirm. Everything on the picked drives will be gone.")
        by_id = {d["id"]: d for d in found["disks"]}
        if layout not in ("single", "mirror", "pairs", "raidz1", "raidz2") or not ids or any(i not in by_id or by_id[i]["in_use"] or by_id[i]["problem"] for i in ids):
            raise Problem("Pick drives and a layout from the list.")
        self.system.change_pools("pool-create", {"name": name, "layout": layout, "disks": ids, **({"for": "cloud"} if cloud else {})})
        self.log("storage", f"{user['name']} made the pool {name} from {len(ids)} drives ({layout}){', only for Kuraboshi Cloud' if cloud else ''}.")

    def pool_remove(self, user, pool, confirm):
        found = self.storage_setup(user)
        p = next((p for p in found["pools"]["pools"] if p["id"] == pool and pool not in ("main", "fast")), None)
        if not p:
            raise Problem("There is no pool like that.", 404)
        inside = [k for k, d in found["pools"]["drives"].items() if d["pool"] == pool]
        if inside and not p.get("missing"):
            raise Problem("There are still shared drives on that pool. Move or remove them first.", 409)
        if not p.get("missing") and any(s["pool"] == pool for s in found["pools"].get("sites", {}).values()):
            raise Problem("Kuraboshi Cloud's files are still on that pool. Move them first, on the website's Settings page.", 409)
        if confirm != "ERASE":
            raise Problem("Type ERASE to confirm.")
        answer = self.system.change_pools("pool-remove", {"pool": pool})
        gone = answer.get("gone", [])
        for sid in answer.get("sites", []):         # it would start over with nothing in it, so the owner decides when
            self.x("update sites set wanted=0 where id=?", int(sid))
            self.alert("The files of a Kuraboshi Cloud website were on the pool that was let go. It is off, and starts over empty.")
        for key in gone:
            self._forget_drive(key)
        self.prepare_storage()
        self.log("storage", f"{user['name']} let the pool {p['name']} go" + (f", with {len(gone)} shared drives that were lost with it." if gone else "."))

    def _forget_drive(self, key):
        with self.lock:
            self.x("delete from trash where drive=?", key)
            if key in {k for k, _, _ in DRIVES}:
                return          # these always exist, and start over empty
            self.x("delete from access where drive=?", key)
            self.x("delete from drives where key=?", key)

    def drive_add(self, user, name, pool):
        found, name = self.storage_setup(user), self._name(name)
        if not found["ready"]:
            raise Problem("Set up the main storage first.", 409)
        self._pool(found, pool)
        if any(d["name"].lower() == name.lower() for d in self.drives()):
            raise Problem("There is already a shared drive by that name.")
        if len(self.drives()) >= 40:
            raise Problem("That's the limit of 40 shared drives.", 409)
        base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:24] or "drive"
        taken, key, n = {d["key"] for d in self.drives()}, base, 1
        while key in taken or (self.drive_dir / key).exists():
            n += 1
            key = f"{base}-{n}"
        self.system.change_pools("drive-add", {"key": key, "name": name, "pool": pool})
        self.x("insert into drives values(?,?,?,?)", key, name, "", self._last_pos() + 1)
        self.log("storage", f"{user['name']} added the shared drive {name}.")
        return key

    def _drive(self, key):
        d = next((d for d in self.drives() if d["key"] == key), None)
        if not d:
            raise Problem("There's no drive by that name.", 404)
        return d

    def drive_remove(self, user, key):
        self.storage_setup(user)
        d = self._drive(key)
        if key in {k for k, _, _ in DRIVES}:
            raise Problem("This one is part of Kuraboshi and can't be removed.")
        self.need_drive(key)
        self.collect_network_trash()
        if any(p.name not in HIDDEN for p in (self.drive_dir / key).iterdir()):
            raise Problem("There are still files on it. Delete or move them first.", 409)
        for r in self.q("select id from trash where drive=?", key):
            self._destroy(r["id"], key)
        self.system.change_pools("drive-remove", {"key": key})
        self._forget_drive(key)
        self.sync_shares()
        self.log("storage", f"{user['name']} removed the shared drive {d['name']}.")

    def drive_move(self, user, key, pool):
        found, d = self.storage_setup(user), self._drive(key)
        self._pool(found, pool)
        now = found["pools"]
        if now["move"].get("state") == "working":
            raise Problem("Another shared drive is being moved. Wait until that is done.", 409)
        if now["move"].get("state") == "interrupted" and (now["move"].get("key"), now["move"].get("to")) != (key, pool):
            raise Problem("First go on with the move that was interrupted.", 409)
        if now["move"].get("state") != "interrupted" and now["drives"].get(key, {}).get("pool", "main") == pool:
            raise Problem("It is already on that pool.")
        self.system.change_pools("drive-move", {"key": key, "to": pool, "name": d["name"]})
        self.log("storage", f"{user['name']} started moving {d['name']} to another pool.")
        self.sync_shares()          # nobody may change files on it while they are copied

    # ---- fast space: a second drive for worlds and machines ----
    FAST_WORDS = {"working": "Worlds and machines are being moved right now. Try again when that is done.",
                  "interrupted": "Moving worlds and machines was interrupted. The owner can go on with it on the Storage page.",
                  "missing": "The fast drive that holds worlds and machines isn't there. The owner can bring back the last copy on the Storage page."}

    def need_fast_ready(self):
        """Worlds and machines may be on a drive of their own. Without it, nothing may be
        written in its place."""
        state = self.system.fast().get("state")
        if state in self.FAST_WORDS:
            raise Problem(self.FAST_WORDS[state], 503)

    def set_fast(self, user, action, disk, confirm):
        found = self.storage_setup(user)
        now = found["fast"].get("state") or "off"
        if not found["ready"]:
            raise Problem("Set up the main storage first.", 409)
        allowed = {"off": ("on",), "on": ("copy", "off"), "missing": ("recover",), "interrupted": ("again",)}.get(now, ())
        if action not in allowed:
            raise Problem("That can't be done right now.", 409)
        if action == "on":
            pick = next((d for d in found["disks"] if d["id"] == disk), None)
            if not pick or pick["in_use"] or pick["problem"]:
                raise Problem("Pick a drive from the list.")
            if confirm != "ERASE":
                raise Problem("Type ERASE to confirm. Everything on that drive will be gone.")
            self.log("storage", f"{user['name']} made fast space on {pick['model']}.")
            self.system.set_fast("on", disk)
        else:
            self.log("storage", f"{user['name']} chose {action} for the fast space.")
            self.system.set_fast(action)

    def keep_fast(self):
        """Run regularly: the nightly copy, and again a few hours later if it didn't work."""
        now, at = self.system.fast(), time.time()
        if now.get("state") != self.fast_state:
            self.fast_state = now.get("state")
            if self.fast_state == "missing":
                self.alert("The fast drive with worlds and machines isn't there any more. Open Storage to bring back the last copy.")
        if now.get("state") != "on" or now.get("copying") or at - now.get("copy_tried", 0) < 6 * 3600:
            return
        last = now.get("copied_at", 0)
        if not last or (at - last > 20 * 3600 and time.localtime(at).tm_hour >= 3):
            self.system.set_fast("copy")

    # ---- phones and computers, and the network drives they open ----
    def _device_label(self, smb_name):
        m = re.fullmatch(r"kd(\d+)", smb_name.lower())
        rows = self.q("select d.name d, u.name u from devices d join users u on u.id=d.user_id where d.id=?", int(m[1])) if m else []
        return f"{rows[0]['u']} on {rows[0]['d']}" if rows else "a removed device"

    def pair(self, name, pw, device):
        """Connect a computer: it proves who is using it once, then gets a key
        of its own. The person's password is never kept on it."""
        token = self.login(name, pw)
        user = self.user_for_token(token)
        self.logout(token)
        self.need(user, "devices")
        device = re.sub(r"[\x00-\x1f<>]", "", device or "").strip()[:40] or "Computer"
        if self.q("select count(*) n from devices where user_id=?", user["id"])[0]["n"] >= 20:
            raise Problem("That's the limit of 20 devices. Remove one first.", 409)
        key = secrets.token_urlsafe(32)
        did = self.x("insert into devices(user_id,name,token,created,seen) values(?,?,?,?,?)",
                     user["id"], device, _sha(key), time.time(), time.time()).lastrowid
        self.log("users", f"{user['name']} added the device {device}.")
        return {"id": did, "token": key}

    def device_for_key(self, key):
        rows = self.q("select * from devices where token=?", _sha(key)) if key else []
        user = self.user_by_id(rows[0]["user_id"]) if rows else None
        if not user or not self.can(user, "devices"):
            raise Problem("This device isn't connected to Kuraboshi any more. Sign in again.", 401)
        if time.time() - rows[0]["seen"] > 60:
            self.x("update devices set seen=? where id=?", time.time(), rows[0]["id"])
        return dict(rows[0]), user

    def device_session(self, device):
        """The page inside the app. It is signed out together with its device."""
        token = self._new_session(device["user_id"])
        self.x("insert into device_sessions values(?,?)", _sha(token), device["id"])
        self.x("delete from device_sessions where token not in (select token from sessions)")
        return token

    def look_around(self):
        """Run regularly, so that answers to people's devices never have to wait for this."""
        self.system.pools()
        self.system.remote()
        self.system.specs.look()

    def specs(self, user):
        self.need(user, "system")
        out = self.system.specs.all()
        limit = self.setting("heat_limit")
        drives = self.system.disks()
        for d in drives:
            d["limit"] = d.pop("own_limit", None) or limit
            d["state"] = self._heat_state(d["temp"], d["limit"])
        out["drives"] = [{k: d.get(k) for k in ("name", "model", "size", "temp", "limit", "state")} for d in drives]
        # M.2 drives answer twice: as a drive of the storage, and as a sensor. Once is enough.
        models = {(d["model"] or "").strip() for d in drives}
        out["temps"] = [t for t in out["temps"] if not t["detail"] or t["detail"] not in models]
        return out

    def device_info(self, device, user):
        remote = self.system.remote(age=90)
        drives = []
        for d in self.drives():
            mode = self.access(user, d["key"]) if self.drive_here(d["key"]) else NONE
            if mode:
                drives.append({"key": d["key"], "name": d["name"], "mode": mode})
        return {"user": user["name"], "device": device["name"], "drives": drives,
                "network_drives": remote["drives"]["state"] == "on" and self.system.ready(),
                "has_password": bool(device["smb"]), "smb_user": f"kd{device['id']}",
                "away_allowed": bool(user["away"]), "away_ip": remote["away"].get("ip") if remote["away"]["state"] == "on" else None,
                "away_name": remote["away"].get("name") if remote["away"]["state"] == "on" else None}

    def device_drives(self, device):
        """A long random password for this one device's network drives."""
        if self.system.remote()["drives"]["state"] != "on":
            raise Problem("Network drives are turned off on the server. The owner can turn them on under Devices.", 409)
        letters = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
        pw = "".join(secrets.choice(letters) for _ in range(32))
        self.x("update devices set smb=1 where id=?", device["id"])
        self.sync_shares({f"kd{device['id']}": pw})
        return {"user": f"kd{device['id']}", "password": pw}

    def device_open(self, device):
        """How many files this device has open on each of its network drives."""
        return self.system.open_files(f"kd{device['id']}") if device["smb"] else {}

    def device_list(self, user):
        rows = self.q("select d.*, u.name owner from devices d join users u on u.id=d.user_id order by d.id")
        return [{"id": r["id"], "name": r["name"], "owner": r["owner"], "mine": r["user_id"] == user["id"], "created": r["created"],
                 "seen": r["seen"], "drives": bool(r["smb"])} for r in rows if r["user_id"] == user["id"] or user["level"] == "owner"]

    def device_remove(self, user, did):
        rows = self.q("select * from devices where id=?", did)
        if not rows or (rows[0]["user_id"] != user["id"] and user["level"] != "owner"):
            raise Problem("That device is gone.", 404)
        with self.lock:
            self.x("delete from sessions where token in (select token from device_sessions where device_id=?)", did)
            self.x("delete from devices where id=?", did)
        self.log("users", f"{user['name']} removed the device {rows[0]['name']}.")
        self.sync_shares()

    def share_plan(self):
        """Exactly who may open which drive over the network, and how."""
        shares = {d["key"]: {"key": d["key"], "name": d["name"], "view": [], "edit": []} for d in self.drives() if self.drive_here(d["key"])}
        users, home_only = [], []
        for r in self.q("select id, user_id from devices where smb=1 order by id"):
            user = self.user_by_id(r["user_id"])
            if not user or not self.can(user, "devices"):
                continue
            who = f"kd{r['id']}"
            users.append(who)
            if not user["away"]:
                home_only.append(who)
            for key, share in shares.items():
                mode = self.access(user, key)
                if mode:
                    share["edit" if mode == EDIT else "view"].append(who)
        return {"users": users, "home_only": home_only, "shares": list(shares.values())}

    def sync_shares(self, passwords=None):
        self.shares_due = True
        if self.system.remote()["drives"]["state"] != "on" or not self.system.ready():
            if passwords:
                raise Problem("The storage isn't available right now.", 503)
            return
        plan = self.share_plan()
        self.system.set_shares({**plan, "passwords": passwords or {}})
        self.shares_for = [s["key"] for s in plan["shares"]]
        self.shares_due = False

    def keep_shares(self):
        """Run regularly: finish a change that couldn't be made at the time."""
        here = [d["key"] for d in self.drives() if self.drive_here(d["key"])]
        if here != self.shares_for:         # a pool came or went, or a drive was moved
            self.shares_due = True
        if self.shares_due:
            self.sync_shares()

    def remote(self, user):
        if user["level"] != "owner":
            raise Problem("Only the owner can see this.", 403)
        out = self.system.remote()
        if out["drives"]["state"] == "on":
            self.keep_shares()
        return out

    def plex_claim(self, user, code):
        self.remote(user)
        self.system.plex_claim((code or "").strip())
        self.log("remote", f"{user['name']} connected Plex to an account.")

    def set_remote(self, user, action):
        self.remote(user)
        if self.system.name == "pretend":
            raise Problem("Practice mode can't do this. It needs an installed server.", 409)
        if action not in ("drives-on", "drives-off", "away-on", "away-off", "plex-on", "plex-off", "machines-on", "machines-off", "sites-on", "sites-off"):
            raise Problem("That isn't something this page does.")
        self.shares_due = True
        self.log("remote", f"{user['name']} chose {action}.")
        self.system.set_remote(action)

    # ---- updates (real server only) ----
    def updates(self, user):
        if user["level"] != "owner":
            raise Problem("Only the owner can see this page.", 403)
        if self.system.name == "pretend":
            raise Problem("Practice mode doesn't update itself.", 404)
        return self.system.updates()

    def update(self, user, action):
        now = self.updates(user)
        if action not in ("check", "now", "back", "auto-on", "auto-off", "key-off"):
            raise Problem("That isn't something the updates page does.")
        if now["busy"]:
            raise Problem("An update is being installed right now.", 409)
        if action in ("now", "back"):
            self.log("update", f"{user['name']} asked for {now['new']['version'] if action == 'now' and now['new'] else 'the version before'}.")
        self.system.update(action)

    def update_key(self, user, text):
        self.updates(user)
        self.system.update_key((text or "").strip())
        self.log("update", f"{user['name']} put in a new update key.")

    today = staticmethod(date.today)

    def watch_updates(self):
        """Without a good key for GitHub the server would quietly stay on its old version, so its owner is told."""
        if self.system.name == "pretend":
            return
        now = self.system.updates()
        if not now.get("apps") and not now.get("apps_busy"):      # they come at night, but a new server shouldn't wait for that
            self.system.update("apps")
        error, until, checked = now.get("key_error"), now.get("key_until"), now.get("checked")
        if not error and checked and time.time() - checked > 4 * 86400:
            error = f"The server couldn't look for new versions since {date.fromtimestamp(checked)}. The Updates page says why."
        if error != self.setting("updates_told"):
            self.set_setting("updates_told", error)
            if error:
                self.alert(error)
        if not until:
            return
        left = (date.fromisoformat(until) - self.today()).days
        step = next((n for n in (0, 3, 14) if left <= n), None)
        if step is None or self.setting("key_told") == f"{until} {step}":
            return
        self.set_setting("key_told", f"{until} {step}")
        self.alert(f"The update key {'ran out' if left < 0 else 'runs out'} on {until}. Put a new one in on the Updates page, so that the server and its apps still get new versions.")

    def app_file(self, name):
        """An app for a phone or computer, or the list that says which version it is."""
        folder = getattr(self.system, "apps", None)
        if not folder or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._-]*\.(json|exe|apk|AppImage|zip)", name) or not (folder / name).is_file():
            raise Problem("This server doesn't have that app yet. The owner can open Updates and choose Look for a new version. It is here a few minutes later.", 404)
        return folder / name

    def apps_here(self):
        folder = getattr(self.system, "apps", None)
        return sorted(f.name for f in folder.iterdir() if f.suffix in (".exe", ".apk", ".AppImage", ".zip")) if folder and folder.is_dir() else []

    def power(self, user, action):
        self.need(user, "restart")
        self.log("power", f"{user['name']} chose {action}.")
        if action == "restart":
            self.system.restart()
        elif action == "shutdown":
            self.system.shut_down(f"asked by {user['name']}")
        else:
            raise Problem("That isn't restart or shutdown.")
