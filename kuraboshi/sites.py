"""Websites, for the owner only.

A website is files you upload, WordPress, an app of your own, or Kuraboshi Cloud.
installer/kuraboshi-site runs each in containers of its own, shut in. Every one
starts private: it can be opened at home and through Tailscale. Publishing gives
it a name on the internet through Cloudflare (see cloudflare.py).
"""
import json
import os
import re
import secrets
import shutil
import socket
import stat
import threading
import time
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .cloudflare import HOST, Cloudflare
from .core import Problem

SCHEMA = """
create table if not exists sites(
  id integer primary key, name text not null, kind text not null, port integer not null, memory integer not null,
  host text, zone text, spa integer not null default 0, secret text not null, listen integer not null default 8080,
  command text not null default '', image text not null default '', env text not null default '{}', keep text not null default '[]',
  wanted integer not null default 0, created real not null);
"""
NAME = re.compile(r"^[^\x00-\x1f<>]{1,40}$")
KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,99}")
IMAGE = re.compile(r"[a-z0-9][a-z0-9._/:-]{0,200}(@sha256:[0-9a-f]{64})?")
PLACE = re.compile(r"(/[A-Za-z0-9][A-Za-z0-9._-]{0,60}){1,5}")
HIDE = re.compile(r"key|secret|password|token|pass$", re.I)
PORTS = range(8100, 8600)
SIZES = [256, 512, 1024, 2048, 4096, 8192, 16384]        # memory, in MB
USUAL = {"files": 256, "wordpress": 1024, "app": 512, "cloud": 1024}
MOST, MOST_FILES, MOST_SIZE = 50, 50_000, 5_000_000_000
# What Kuraboshi Cloud is told, in the order the page asks for it.
CLOUD = [("CLOUD_NAME", "Name of the site", "Kuraboshi Cloud"), ("CLOUD_COMPANY", "Company", "Kuraboshi"), ("CLOUD_PLACE", "State whose law applies", "California"),
         ("CLOUD_CONTACT", "Contact email", ""), ("CLOUD_ADDRESS", "Mailing address for the terms. A PO box works", ""), ("CLOUD_CAPACITY_GB", "Most you will sell, in GB. 0 is most of the free space", "1000"),
         ("STRIPE_KEY", "Stripe secret key. Start with the test one, sk_test", ""), ("STRIPE_WEBHOOK_SECRET", "Stripe webhook secret, whsec", ""), ("STRIPE_TAX", "Write on once Stripe Tax is set up", ""),
         ("SMTP_HOST", "Email server", ""), ("SMTP_PORT", "Email server port", "587"), ("SMTP_USER", "Email sign-in", ""), ("SMTP_PASSWORD", "Email password", ""), ("MAIL_FROM", "Emails come from", "")]


class Ear(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None             # being sent on is an answer too


class Sites:
    def __init__(self, core, connect=Cloudflare):
        self.core, self.system, self.connect = core, core.system, connect
        core.con.executescript(SCHEMA)
        self.root = core.store / "websites"
        self.at, self.now = 0, {"sites": {}, "tunnel": "off"}
        self.lock = threading.RLock()
        self.night_told = {}
        self.open = urllib.request.build_opener(urllib.request.ProxyHandler({}), Ear).open
        self.secret_file = Path(core.data) / "cloudflare.json"

    # ---- small helpers ----
    def _get(self, sid):
        rows = [dict(r) for r in self.core.q("select * from sites where id=?", sid)]
        if not rows:
            raise Problem("That website is gone.", 404)
        return rows[0]

    def on(self):
        return self.system.remote().get("sites", {}).get("state") == "on"

    def _need(self):
        if not self.on():
            raise Problem("Websites are turned off.", 409)
        if not self.system.ready():
            raise Problem("The storage isn't available, so websites can't be used.", 503)

    def dir(self, sid):
        return self.root / str(sid)

    def helper(self, action, *args, stdin=None):
        return self.system.game("site-" + action, *args, stdin=stdin)

    def states(self, fresh=False):
        if fresh or time.monotonic() - self.at > 2:
            self.now = self.helper("list") if self.on() else {"sites": {}, "tunnel": "off"}
            self.at = time.monotonic()
        return self.now

    def memory_in_use(self):
        """What the websites that are on may use, in GB, for what is left for games and machines."""
        return sum(r["memory"] for r in self.core.q("select memory from sites where wanted=1")) / 1024

    def answers(self, s):
        """What the website says to a visitor: (status, where it sends them), or None."""
        try:
            with self.open(urllib.request.Request(f"http://127.0.0.1:{s['port']}/", headers={"User-Agent": "Kuraboshi"}), timeout=3) as r:
                return r.status, ""
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers.get("Location") or ""
        except (OSError, ValueError):
            return None

    # ---- Kuraboshi Cloud on a pool of its own ----
    def _moving(self, sid):
        """The move of its files that is going on, if there is one."""
        m = self.system.pools(age=5)["move"]
        return m if m.get("key") == f"site:{sid}" and m.get("state") in ("working", "interrupted") else None

    def _still(self, s):
        if s["kind"] == "cloud" and self._moving(s["id"]):
            raise Problem("Its files are being moved to another pool. Wait until that's done.", 409)

    def _cloud_pools(self):
        """Where Kuraboshi Cloud may save: a pool that is only for it, or the main storage."""
        return [p for p in self.system.pools()["pools"] if not p.get("missing") and (p["id"] == "main" or p.get("for") == "cloud")]

    def _place(self, sid):
        now, m = self.system.pools(age=5), self._moving(sid)
        at = now.get("sites", {}).get(str(sid), {"pool": "main", "here": True})
        names = {p["id"]: p["name"] for p in now["pools"]}
        return {"pool": at["pool"], "name": names.get(at["pool"], "Main storage"), "here": at["here"] or bool(m), "step": m.get("step", "") if m else "", "to": names.get(m["to"], "") if m else "",
                "error": now["move"].get("error", "") if now["move"].get("of") == f"site:{sid}" else "",
                "pools": self.cloud_pools()}

    def cloud_pools(self):
        return [{"id": p["id"], "name": p["name"], "free": p.get("free")} for p in self._cloud_pools()]

    def move(self, sid, pool):
        """Everything that a Kuraboshi Cloud website saved goes to another pool. It is off meanwhile."""
        self._need()
        s = self._get(sid)
        if s["kind"] != "cloud":
            raise Problem("Only Kuraboshi Cloud can use a pool of its own.")
        with self.lock:
            now = self.system.pools()
            if pool not in [p["id"] for p in self._cloud_pools()]:
                raise Problem("That pool isn't there right now, or it isn't for Kuraboshi Cloud.", 409)
            if now["move"].get("state") in ("working", "interrupted"):
                raise Problem("Other files are being moved. Wait until that is done.", 409)
            if now.get("sites", {}).get(str(sid), {}).get("pool", "main") == pool:
                raise Problem("It is already on that pool.")
            if self.states(fresh=True)["sites"].get(str(sid), {}).get("night", {}).get("doing"):
                raise Problem("It's making its copy. Wait until that's done.", 409)
            self.system.change_pools("drive-move", {"key": f"site:{sid}", "to": pool, "name": s["name"], "on": bool(s["wanted"])})
        self.core.log("sites", f"The files of {s['name']} are being moved to another pool.")
        return self.detail(sid)

    def keep_moving(self):
        """A move that was cut short goes on by itself, because its website is off until then."""
        if self.system.pools(age=60)["move"].get("state") != "interrupted":
            return
        m = self.system.pools()["move"]
        if m.get("state") == "interrupted" and str(m.get("key", "")).startswith("site:"):
            self.system.change_pools("drive-move", {"key": m["key"], "to": m["to"], "name": m.get("name", ""), "on": bool(m.get("on"))})

    def state_of(self, s, now):
        unit = now["sites"].get(str(s["id"]), {})
        if unit.get("job", {}).get("doing"):
            return "busy"
        if s["kind"] == "cloud" and self._moving(s["id"]):
            return "busy"
        if unit.get("state") in ("active", "activating", "reloading"):
            return "running" if self.answers(s) else "starting"
        if unit.get("state") == "deactivating":
            return "stopping"
        return "failed" if unit.get("state") == "failed" else "stopped"

    @staticmethod
    def here():
        """This server's address at home."""
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            try:
                s.connect(("192.0.2.1", 9))         # nothing is sent
                return s.getsockname()[0]
            except OSError:
                return "127.0.0.1"

    # ---- looking ----
    def view(self, s, now=None, full=False):
        now = now or self.states()
        unit = now["sites"].get(str(s["id"]), {})
        out = {k: s[k] for k in ("id", "name", "kind", "port", "memory", "host")}
        out.update(state=self.state_of(s, now), used=unit.get("memory", 0), trouble=unit.get("job", {}).get("error", ""), doing=unit.get("job", {}).get("doing", ""),
                   empty=s["kind"] != "wordpress" and not s["image"] and not self._any(s["id"]))
        if out["state"] == "busy" and not out["doing"]:
            out["doing"] = "move"
        if full:
            env = json.loads(s["env"])
            out.update(spa=bool(s["spa"]), listen=s["listen"], command=s["command"], image=s["image"], keep=json.loads(s["keep"]),
                       env=[{"key": k, "value": "" if HIDE.search(k) else v, "hidden": bool(HIDE.search(k))} for k, v in env.items()], sizes=SIZES)
            if s["kind"] == "cloud":
                out["place"] = self._place(s["id"])
                out["fields"] = [{"key": k, "label": label, "value": "" if HIDE.search(k) else env.get(k, usual), "hidden": bool(HIDE.search(k)), "set": bool(env.get(k))} for k, label, usual in CLOUD]
        return out

    def _any(self, sid):
        try:
            return any((self.dir(sid) / "files").iterdir())
        except OSError:
            return False

    def list(self):
        state = self.system.remote().get("sites", {"state": "off"})
        if state["state"] != "on" or not self.system.ready():
            return {"state": state["state"] if state["state"] != "on" else "no-storage", "error": state.get("error", ""), "sites": [], "cloudflare": None}
        now = self.states()
        rows = [dict(r) for r in self.core.q("select * from sites order by id")]
        with ThreadPoolExecutor(8) as pool:
            return {"state": "on", "error": "", "sites": list(pool.map(lambda s: self.view(s, now), rows)), "cloudflare": self.cloudflare_state(now)}

    def detail(self, sid):
        self._need()
        return self.view(self._get(sid), full=True)

    def log(self, sid):
        s = self._get(sid)
        return {"lines": self.helper("log", sid)["lines"], "state": self.state_of(s, self.states()), "used": self.states()["sites"].get(str(sid), {}).get("memory", 0)}

    def files(self, sid):
        self._get(sid)
        base, out, total, count = self.dir(sid) / "files", [], 0, 0
        for folder, dirs, files in os.walk(base):
            dirs.sort()
            for f in sorted(files):
                st = os.lstat(os.path.join(folder, f))
                count, total = count + 1, total + st.st_size
                if len(out) < 300:
                    out.append({"path": os.path.relpath(os.path.join(folder, f), base), "size": st.st_size, "at": st.st_mtime})
        return {"files": out, "count": count, "size": total}

    # ---- making and changing ----
    def _next(self):
        """A number that nothing here ever used. After a new install there can be files of a website that isn't in the list."""
        used = {r["id"] for r in self.core.q("select id from sites")} | {int(n) for n in self.system.pools().get("sites", {})}
        if self.root.is_dir():
            used |= {int(p.name) for p in self.root.iterdir() if p.name.isdigit()}
        return max(used, default=0) + 1

    def find_again(self):
        """After a new install: a Kuraboshi Cloud whose files are on a pool is in the list again, turned off."""
        for n, at in self.system.pools(age=60).get("sites", {}).items():
            sid, old = int(n), self.dir(n) / "setup.json"
            if at.get("pool", "main") == "main" or self.core.q("select 1 from sites where id=?", sid) or not self.dir(n).is_dir():
                continue
            with self.lock:
                if self.core.q("select 1 from sites where id=?", sid) or not self.dir(n).is_dir():
                    continue
                try:
                    was = json.loads(old.read_text())
                except (OSError, ValueError):
                    was = {}
                taken = {r["port"] for r in self.core.q("select port from sites")}
                port = was.get("port") if was.get("port") in PORTS and was.get("port") not in taken else next(p for p in PORTS if p not in taken)
                env = {k: v for k, v in (was.get("env") or {}).items() if k in {c[0] for c in CLOUD}} or {k: usual for k, _, usual in CLOUD if usual}
                self.core.x("insert into sites(id,name,kind,port,memory,secret,listen,env,keep,image,created) values(?,?,?,?,?,?,?,?,?,?,?)", sid, str(at.get("name") or "Kuraboshi Cloud")[:40], "cloud", port,
                            was.get("memory") if was.get("memory") in SIZES else USUAL["cloud"], secrets.token_hex(24), 8800, json.dumps(env), json.dumps(["/data", "/files", "/backup"]), "", time.time())
                self.core.alert(f"{at.get('name') or 'Kuraboshi Cloud'} was found on its pool, with its files. It is off. Look at its settings under Hosting, then start it.")

    def create(self, name, kind, image="", pool=None):
        self._need()
        name = (name or "").strip()
        if not NAME.match(name):
            raise Problem("Give the website a name of up to 40 characters.")
        if kind not in USUAL:
            raise Problem("Pick one of the kinds listed.")
        if kind == "cloud":             # a pool that is only for it is used, unless the owner says otherwise
            pools = [p["id"] for p in self._cloud_pools()]
            pool = pool or next((p for p in pools if p != "main"), "main")
            if pool != "main" and pool not in pools:
                raise Problem("That pool isn't there right now, or it isn't for Kuraboshi Cloud.", 409)
        with self.lock:
            taken = {r["port"] for r in self.core.q("select port from sites")}
            if len(taken) >= MOST:
                raise Problem(f"That's the most websites this server can have, {MOST}.")
            port = next(p for p in PORTS if p not in taken)
            cloud = kind == "cloud"
            env = {k: usual for k, _, usual in CLOUD if usual} if cloud else {}
            sid = self._next()
            self.core.x("insert into sites(id,name,kind,port,memory,secret,listen,env,keep,image,created) values(?,?,?,?,?,?,?,?,?,?,?)", sid, name, kind, port, USUAL[kind], secrets.token_hex(24),
                              8800 if cloud else 8080, json.dumps(env), json.dumps(["/data", "/files", "/backup"] if cloud else ["/data"]), "", time.time())
            try:
                if kind == "app" and image:
                    self.change(sid, {"image": image})
                shutil.rmtree(self.dir(sid), ignore_errors=True)
                (self.dir(sid) / "files").mkdir(parents=True)
                os.chmod(self.dir(sid) / "files", 0o755)
                self._write(self._get(sid))
                if kind == "cloud" and pool != "main":
                    self.system.change_pools("cloud-add", {"key": f"site:{sid}", "pool": pool, "name": name})
            except Exception:
                self.core.x("delete from sites where id=?", sid)
                shutil.rmtree(self.dir(sid), ignore_errors=True)
                raise
        self.core.log("sites", f"The website {name} was made.")
        if kind == "wordpress" or image:
            self._start(sid)
        return self.detail(sid)

    def change(self, sid, b):
        """Only what is in b changes. A hidden value that is left empty stays what it was."""
        s, new = self._get(sid), {}
        if "name" in b:
            new["name"] = (b["name"] or "").strip()
            if not NAME.match(new["name"]):
                raise Problem("Give the website a name of up to 40 characters.")
        if "memory" in b:
            if b["memory"] not in SIZES or (s["kind"] == "wordpress" and b["memory"] < 512):
                raise Problem("Pick one of the sizes listed." if b["memory"] not in SIZES else "WordPress needs at least 512 MB.")
            new["memory"] = b["memory"]
        if "spa" in b:
            new["spa"] = int(bool(b["spa"]))
        if s["kind"] == "app":
            if "listen" in b:
                if not isinstance(b["listen"], int) or not 1 <= b["listen"] <= 65535:
                    raise Problem("The port is a number from 1 to 65535.")
                new["listen"] = b["listen"]
            if "command" in b:
                new["command"] = (b["command"] or "").strip()
                if len(new["command"]) > 500 or not new["command"].isprintable():
                    raise Problem("The start command is one line of up to 500 characters.")
            if "image" in b:
                new["image"] = (b["image"] or "").strip()
                if new["image"] and not IMAGE.fullmatch(new["image"]):
                    raise Problem("That isn't the name of an image. It looks like ghost:5-alpine or ghcr.io/someone/app:latest.")
            if "keep" in b:
                keep = list(dict.fromkeys(k.strip().rstrip("/") for k in b["keep"] if k.strip()))
                if len(keep) > 8 or any(not PLACE.fullmatch(k) for k in keep) or len({k.strip("/").replace("/", "-") for k in keep}) != len(keep):
                    raise Problem("Folders to keep look like /data or /app/uploads, up to 8 of them.")
                new["keep"] = json.dumps(keep)
        if "env" in b and s["kind"] in ("app", "cloud"):
            old, env = json.loads(s["env"]), {}
            for e in b["env"][:200]:
                k, v = (e.get("key") or "").strip(), e.get("value") or ""
                if not k and not v:
                    continue
                if not KEY.fullmatch(k) or len(v) > 10_000 or "\0" in v:
                    raise Problem(f"The setting {k[:40] or '(no name)'} isn't valid. Names are letters, numbers and _.")
                env[k] = old.get(k, "") if HIDE.search(k) and not v and k in old else v
            new["env"] = json.dumps(env)
        if new:
            self.core.x(f"update sites set {','.join(k + '=?' for k in new)} where id=?", *new.values(), sid)
        return self._get(sid)

    def save(self, sid, b):
        self._need()
        self._still(self._get(sid))
        with self.lock:
            s = self.change(sid, b)
            if self._is_on(sid):
                self._restart(sid)
            else:
                self._write(s)
        return self.detail(sid)

    def _write(self, s, fresh=False):
        env = json.loads(s["env"])
        if s["kind"] == "cloud":
            env = {**{k: v for k, v in env.items() if v != ""}, "CLOUD_URL": f"https://{s['host']}" if s["host"] else f"http://{self.here()}:{s['port']}"}
        out = {"kind": s["kind"], "port": s["port"], "memory": s["memory"], "spa": bool(s["spa"]), "host": s["host"], "secret": s["secret"], "listen": s["listen"],
               "command": s["command"], "image": s["image"], "env": env, "keep": json.loads(s["keep"]), "fresh": fresh}
        path = self.dir(s["id"]) / "setup.json"
        fd = os.open(path.with_suffix(".new"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(out, f)
        os.replace(path.with_suffix(".new"), path)

    # ---- on and off ----
    def _is_on(self, sid):
        return self.states(fresh=True)["sites"].get(str(sid), {}).get("state") in ("active", "activating", "deactivating")

    def _start(self, sid, fresh=False):
        s = self._get(sid)
        if s["kind"] != "wordpress" and not s["image"] and not self._any(sid):
            raise Problem("Upload its files first.", 409)
        self._write(s, fresh)
        self.helper("start", sid)
        self.core.x("update sites set wanted=1 where id=?", sid)
        self.states(fresh=True)

    def _restart(self, sid, fresh=False):
        self.helper("stop", sid)
        self._start(sid, fresh)

    def power(self, sid, action):
        self._need()
        s = self._get(sid)
        if self.states(fresh=True)["sites"].get(str(sid), {}).get("job", {}).get("doing"):
            raise Problem("It's busy with a backup. Wait until that's done.", 409)
        self._still(s)
        with self.lock:
            if action == "start":
                if not self._is_on(sid):
                    self._start(sid)
            elif action == "stop":
                self.helper("stop", sid)
                self.core.x("update sites set wanted=0 where id=?", sid)
            elif action == "restart":
                self._restart(sid)
            elif action == "update":
                self._restart(sid, fresh=True)
            else:
                raise Problem("That isn't something a website does.")
            self.states(fresh=True)
        return self.view(s)

    def keep_running(self):
        """After the server was restarted, bring back what was on."""
        self.keep_moving()
        if self.on() and self.system.ready():
            self.find_again()
        if not self.core.q("select 1 from sites where wanted=1 limit 1") or not self.on() or not self.system.ready():
            return
        known = self.states(fresh=True)["sites"]
        for r in self.core.q("select id from sites where wanted=1"):
            if str(r["id"]) not in known and not self._moving(r["id"]):        # not started since the server came on
                try:
                    self._start(r["id"])
                except Exception as exc:            # the others still get their turn
                    print(f"Website {r['id']} didn't start: {exc}", flush=True)

    def keep_copies(self):
        """Run regularly: Kuraboshi Cloud's nightly copy, and again a few hours later if it didn't work."""
        clouds = self.core.q("select * from sites where kind='cloud' and wanted=1")
        if not clouds or not self.on() or not self.system.ready():
            return
        now, at = self.states(), time.time()
        for s in clouds:
            unit = now["sites"].get(str(s["id"]), {})
            night = unit.get("night") or {}
            if night.get("doing"):
                continue
            wrong = night.get("error") or night.get("damage")
            if wrong and at - self.night_told.get(s["id"], 0) > 20 * 3600:
                self.night_told[s["id"]] = at
                self.core.alert(f"The nightly copy of {s['name']} {'has damaged files' if not night.get('error') else 'did not work'}. Open Websites to see why.")
            if unit.get("state") != "active" or at - night.get("tried", 0) < 6 * 3600:
                continue
            last = night.get("at", 0)
            due = not last or (at - last > 20 * 3600 and time.localtime(at).tm_hour >= 3)
            if due and self.state_of(s, now) == "running":     # one that is still being built can't copy yet
                try:
                    self.helper("night", s["id"])
                except Exception as exc:            # the others still get their turn
                    print(f"The copy of website {s['id']} didn't start: {exc}", flush=True)

    def remove(self, sid):
        self._need()
        s = self._get(sid)
        self._still(s)
        with self.lock:
            if s["host"]:
                self.unpublish(sid)
            self.helper("forget", sid)
            self.core.x("delete from sites where id=?", sid)
            self.states(fresh=True)
        self.core.log("sites", f"The website {s['name']} was deleted.")

    # ---- its files ----
    def _batch(self, sid, batch):
        if not re.fullmatch(r"[a-z0-9]{8,32}", batch or ""):
            raise Problem("That upload isn't valid.")
        return self.dir(sid) / f"incoming-{batch}"

    def upload_to(self, sid, batch, path):
        """Where the next file of an upload goes. Nothing of it is live until finish()."""
        self._need()
        if self._get(sid)["kind"] == "wordpress":
            raise Problem("WordPress has its own files. Add themes and plugins in its own pages.")
        base = self._batch(sid, batch)
        if not base.exists():
            for old in self.dir(sid).glob("incoming-*"):        # left by one that broke off
                if time.time() - old.stat().st_mtime > 86400:
                    shutil.rmtree(old, ignore_errors=True)
        target = base / self._clean(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    @staticmethod
    def _clean(path):
        parts = [p for p in (path or "").replace("\\", "/").split("/") if p not in ("", ".")]
        if not parts or len(parts) > 30 or any(p == ".." or len(p.encode()) > 200 or not p.isprintable() or ":" in p for p in parts):
            raise Problem(f"The name {str(path)[:80]} can't be used.")
        return Path(*parts)

    def finish(self, sid, batch):
        """Puts an upload in place of what was there, all at once."""
        s, base = self._get(sid), self._batch(sid, batch)
        self._still(s)
        try:
            found = [p for p in base.rglob("*") if p.is_file()] if base.is_dir() else []
            if not found:
                raise Problem("Nothing was uploaded.")
            if len(found) == 1 and found[0].name.lower().endswith(".zip"):
                self._unpack(found[0], base)
            self._lift(base)
            for folder, dirs, files in os.walk(base):
                os.chmod(folder, 0o755)
                for f in files:
                    os.chmod(os.path.join(folder, f), 0o755 if os.stat(os.path.join(folder, f)).st_mode & stat.S_IXUSR else 0o644)
            if s["kind"] == "files" and not (base / "index.html").is_file():
                raise Problem("There is no index.html at the top of it. That's the page a website opens with.")
            if s["kind"] == "cloud" and not ((base / "Dockerfile").is_file() and (base / "nokaze_cloud").is_dir()):
                raise Problem("That isn't Kuraboshi Cloud. Upload kuraboshi-cloud.zip as you got it.")
            with self.lock:
                now, old = self.dir(sid) / "files", self.dir(sid) / f"incoming-old{batch}"
                if now.exists():
                    os.rename(now, old)
                os.rename(base, now)
                shutil.rmtree(old, ignore_errors=True)
        finally:
            shutil.rmtree(base, ignore_errors=True)
        with self.lock:
            self._restart(sid) if self._is_on(sid) else self._start(sid)
        self.core.log("sites", f"New files for the website {s['name']}.")
        return self.detail(sid)

    def _unpack(self, file, base):
        room, total = shutil.disk_usage(base).free, 0
        try:
            with zipfile.ZipFile(file) as z:
                entries = [i for i in z.infolist() if not i.is_dir() and not i.filename.startswith("__MACOSX/") and not i.filename.endswith(".DS_Store")]
                if len(entries) > MOST_FILES or sum(i.file_size for i in entries) > min(MOST_SIZE, room * 0.9):
                    raise Problem("There is too much in that .zip file.")
                for i in entries:
                    mode = i.external_attr >> 16
                    if stat.S_IFMT(mode) not in (0, stat.S_IFREG):
                        continue            # links and the like could lead out of the folder
                    target = base / "unpacked" / self._clean(i.filename)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with z.open(i) as src, open(target, "wb") as out:
                        while block := src.read(1 << 20):
                            total += len(block)
                            if total > MOST_SIZE:
                                raise Problem("There is too much in that .zip file.")
                            out.write(block)
                    os.chmod(target, 0o755 if mode & 0o100 else 0o644)
        except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, OSError) as exc:
            raise Problem("That .zip file couldn't be opened." if not isinstance(exc, OSError) else f"That .zip file couldn't be unpacked: {exc.strerror}.")
        if not (base / "unpacked").is_dir():
            raise Problem("That .zip file is empty.")
        file.unlink()
        for left in list(base.iterdir()):
            if left.name != "unpacked":
                shutil.rmtree(left) if left.is_dir() else left.unlink()
        for thing in list((base / "unpacked").iterdir()):
            os.rename(thing, base / (thing.name if thing.name != "unpacked" else "unpacked-"))
        (base / "unpacked").rmdir()
        if (base / "unpacked-").exists():
            os.rename(base / "unpacked-", base / "unpacked")

    @staticmethod
    def _lift(base):
        """A .zip often holds one folder with everything in it. What counts is what's inside."""
        inside = list(base.iterdir())
        if len(inside) == 1 and inside[0].is_dir():
            hold = base / f"lift-{secrets.token_hex(4)}"
            os.rename(inside[0], hold)
            for thing in list(hold.iterdir()):
                os.rename(thing, base / thing.name)
            hold.rmdir()

    # ---- backups ----
    def copies(self, sid):
        self._need()
        found = self.helper("copies", sid)
        if self._get(sid)["kind"] == "cloud":
            return {"copies": None, "night": found.get("night") or {}}
        return {"copies": found["copies"]}

    def copy(self, sid, action, which=None):
        self._need()
        s = self._get(sid)
        if s["kind"] == "cloud":
            if action != "copy":
                raise Problem("Kuraboshi Cloud makes its own backups.")
            if self.state_of(s, self.states(fresh=True)) != "running":
                raise Problem("Start the website first. It makes the copy itself.", 409)
            self.helper("night", sid)
            return self.copies(sid)
        self.helper(*((action, sid) if action == "copy" else (action, sid, which)))
        self.states(fresh=True)
        return self.copies(sid)

    # ---- Kuraboshi Cloud's own commands ----
    def cloud(self, sid, action, email=""):
        self._need()
        text = self.helper(action, sid, stdin=email or None)["text"]
        link = re.search(r"https?://\S+", text)
        return {"text": text, "link": link[0] if link and action == "owner" else None}

    # ---- out on the internet ----
    def _account(self):
        try:
            return json.loads(self.secret_file.read_text())
        except (OSError, ValueError):
            return None

    def _account_or_no(self):
        a = self._account()
        if not a:
            raise Problem("Connect Cloudflare first.", 409)
        return a

    def _keep_account(self, a):
        fd = os.open(self.secret_file.with_suffix(".new"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(a, f)
        os.replace(self.secret_file.with_suffix(".new"), self.secret_file)

    def cloudflare_state(self, now=None):
        a = self._account()
        if not a:
            return None
        return {"domains": [d["name"] for d in a["domains"]], "on": (now or self.states())["tunnel"] in ("active", "activating")}

    def cloudflare_check(self):
        """Asks Cloudflare itself whether this server is connected."""
        a = self._account_or_no()
        return {"state": self.connect(a["token"]).state(a["account"], a["tunnel"])}

    def cloudflare_on(self, token):
        self._need()
        token = (token or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{20,200}", token):
            raise Problem("That isn't a Cloudflare API token.")
        with self.lock:
            cf, before = self.connect(token), self._account()
            domains = [d for d in cf.domains() if d["ready"]]
            if not domains:
                raise Problem("There is no working domain that this token may use. Add your domain to Cloudflare first, and wait until it says Active.")
            if before and before["account"] in [d["account"] for d in domains]:         # a new token for the same account
                a = {**before, "token": token, "domains": [d for d in domains if d["account"] == before["account"]]}
                self._keep_account(a)
                return self.cloudflare_state()
            if before:
                raise Problem("Another Cloudflare account is connected. Disconnect it first.", 409)
            account = domains[0]["account"]
            tunnel, key = cf.make_tunnel(account, "Kuraboshi " + secrets.token_hex(3))
            try:
                self.helper("tunnel-on", stdin=key)
                cf.routes(account, tunnel, {})
                self._keep_account({"token": token, "account": account, "tunnel": tunnel, "domains": [d for d in domains if d["account"] == account]})
            except Exception:
                self.helper("tunnel-off")
                cf.drop_tunnel(account, tunnel)
                raise
            self.states(fresh=True)
        self.core.log("sites", "Cloudflare was connected.")
        return self.cloudflare_state()

    def cloudflare_off(self):
        a = self._account_or_no()
        with self.lock:
            for r in self.core.q("select id from sites where host is not null"):
                self.unpublish(r["id"])
            self.helper("tunnel-off")
            try:
                self.connect(a["token"]).drop_tunnel(a["account"], a["tunnel"])
            except Problem as exc:          # a token that doesn't work any more must not keep you here
                print(f"The tunnel stayed at Cloudflare: {exc.text}", flush=True)
            self.secret_file.unlink(missing_ok=True)
            self.states(fresh=True)
        self.core.log("sites", "Cloudflare was disconnected.")

    def _routes(self, a, more=None, less=None):
        sites = {}
        for r in self.core.q("select id, host, kind, listen from sites where host is not null"):
            if r["id"] != less:
                sites[r["host"]] = (f"site-{r['id']}", self._inside(r))
        if more:
            sites[more["host"]] = (f"site-{more['id']}", self._inside(more))
        self.connect(a["token"]).routes(a["account"], a["tunnel"], sites)

    @staticmethod
    def _inside(s):
        return {"files": 8080, "wordpress": 80}.get(s["kind"]) or s["listen"]

    def publish(self, sid, host):
        self._need()
        a, s = self._account_or_no(), self._get(sid)
        host = (host or "").strip().lower().rstrip(".")
        zone = next((d for d in sorted(a["domains"], key=lambda d: -len(d["name"])) if host == d["name"] or host.endswith("." + d["name"])), None)
        if not HOST.fullmatch(host) or not zone:
            raise Problem("Use one of your domains at Cloudflare, or a name in front of it, like www.")
        if host[:-len(zone["name"])].count(".") > 1:
            raise Problem("Use only one name in front of the domain. Cloudflare's free certificate doesn't cover more.")
        if self.core.q("select 1 from sites where host=? and id!=?", host, sid):
            raise Problem("Another website here uses that address.", 409)
        seen = self.answers(s)
        if not seen:
            raise Problem("Start the website first, and see that it works.", 409)
        if s["kind"] == "wordpress" and "wp-admin/install.php" in seen[1]:
            raise Problem("Finish setting up WordPress first. Until then, the first visitor could take it over.", 409)
        with self.lock:
            if s["host"] and s["host"] != host:
                self.unpublish(sid)
            cf = self.connect(a["token"])
            cf.point(zone["id"], host, a["tunnel"])
            try:
                self._routes(a, more={**s, "host": host})
            except Problem:
                cf.unpoint(zone["id"], host, a["tunnel"])
                raise
            self.core.x("update sites set host=?, zone=? where id=?", host, zone["id"], sid)
            self._restart(sid)
        self.core.log("sites", f"{s['name']} is public at {host}.")
        return self.detail(sid)

    def unpublish(self, sid):
        s, a = self._get(sid), self._account()
        if not s["host"]:
            return self.view(s)
        with self.lock:
            # Here first, so it is private even when Cloudflare can't be reached.
            self.core.x("update sites set host=null, zone=null where id=?", sid)
            if self._is_on(sid):
                self._restart(sid)
            if a:
                try:
                    self._routes(a)
                    self.connect(a["token"]).unpoint(s["zone"], s["host"], a["tunnel"])
                except Problem as exc:
                    self.core.log("sites", f"{s['name']} is private again, but its name stayed at Cloudflare: {exc.text}")
        self.core.log("sites", f"{s['name']} is private again.")
        return self.view(self._get(sid))
