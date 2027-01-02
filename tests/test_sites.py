"""Checks for websites, with stand-ins for the helper and for Cloudflare.
Real ones run in ci/vm-test.py."""
import importlib.machinery
import importlib.util
import io
import json
import os
import stat
import sys
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from kuraboshi.system import SystemTrouble
from test_devices import client, person
from test_linux import PW
from test_minecraft import rig  # noqa: F401  the same stand-in server

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="websites only run on Linux")


class FakeCloudflare(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def answer(self, result, code=200, errors=()):
        data = json.dumps({"success": code == 200, "result": result, "errors": [{"message": e} for e in errors]}).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def handle_any(self):
        s, path = self.server, self.path.split("?")[0]
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or "null")
        s.asked.append((self.command, path, body))
        if self.headers["Authorization"] != "Bearer " + "t" * 40:
            return self.answer(None, 403, ["Authentication error"])
        if path == "/zones":
            return self.answer([{"name": "nokaze.example", "id": "z1", "status": "active", "account": {"id": "acc"}}, {"name": "slow.example", "id": "z2", "status": "pending", "account": {"id": "acc"}}])
        if path == "/accounts/acc/cfd_tunnel" and self.command == "POST":
            return self.answer({"id": "tun-1", "token": "k" * 60})
        if path.endswith("/configurations"):
            s.ingress = body["config"]["ingress"]
            return self.answer({})
        if path == "/zones/z1/dns_records" and self.command == "GET":
            return self.answer(s.records)
        if path == "/zones/z1/dns_records":
            s.records.append({**body, "id": f"r{len(s.asked)}"})
            return self.answer(s.records[-1])
        if path.startswith("/zones/z1/dns_records/"):
            s.records[:] = [r for r in s.records if r["id"] != path.rsplit("/", 1)[1]]
            return self.answer({})
        if path == "/accounts/acc/cfd_tunnel/tun-1" and self.command == "GET":
            return self.answer({"status": "healthy"})
        return self.answer({})
    do_GET = do_POST = do_PUT = do_DELETE = handle_any


@pytest.fixture
def web(rig, monkeypatch):  # noqa: F811
    app, helper, c, tmp = rig
    helper.sites, helper.told, helper.copies = {}, [], []
    plain = helper.__class__.__call__

    def call(self, *args, stdin=None):
        if args[0] == "remote":
            return {**plain(self, *args), "sites": {"state": "on"}}
        if args[0] == "site-list":
            return {"sites": self.sites, "tunnel": "active" if any(t[0] == "site-tunnel-on" for t in self.told) else "off"}
        if args[0].startswith("site-"):
            self.told.append((*args, stdin) if stdin else args)
            if args[0] == "site-start":
                self.sites[args[1]] = {"state": "active", "memory": 1000, "job": {}}
            if args[0] == "site-stop" and args[1] in self.sites:
                self.sites[args[1]]["state"] = "inactive"
            if args[0] == "site-forget":
                self.sites.pop(args[1], None)
            return {"lines": ["hello"], "copies": self.copies, "text": "Open http://192.0.2.1:8100/reset/abc now", "ok": True}
        return plain(self, *args, stdin=stdin)
    monkeypatch.setattr(helper.__class__, "__call__", call)
    monkeypatch.setattr(app.state.sites, "answers", lambda s: app.state.sites.says)
    app.state.sites.says = (200, "")
    server = HTTPServer(("127.0.0.1", 0), FakeCloudflare)
    server.asked, server.records, server.ingress = [], [], None
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr("kuraboshi.cloudflare.API", f"http://127.0.0.1:{server.server_port}")
    yield app, helper, c, tmp, server
    server.shutdown()


def setup_of(tmp, sid=1):
    return json.loads((tmp / f"pool/websites/{sid}/setup.json").read_text())


def send(c, sid, files, batch="abcdef123456"):
    for path, data in files.items():
        r = c.put(f"/api/sites/{sid}/files", params={"batch": batch, "path": path}, content=data)
        if r.status_code != 200:
            return r
    return c.post(f"/api/sites/{sid}/files", json={"text": batch})


def zipped(files, links=()):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
        for name, to in links:
            i = zipfile.ZipInfo(name)
            i.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(i, to)
    return out.getvalue()


def test_only_the_owner(web):
    app, helper, c, tmp, _ = web
    c.post("/api/sites", json={"name": "Mine", "kind": "files"})
    person(app, c, "Adam", level="admin")
    adam = client(app)
    adam.post("/api/login", json={"name": "Adam", "password": PW})
    assert adam.get("/api/files?drive=nokaze&path=").status_code in (200, 403)
    for method, path in (("GET", ""), ("GET", "/1"), ("GET", "/1/log"), ("GET", "/1/files"), ("GET", "/1/copies"), ("GET", "/cloudflare"), ("DELETE", "/1"), ("DELETE", "/cloudflare"), ("DELETE", "/1/public"), ("POST", "/1/copies")):
        assert adam.request(method, "/api/sites" + path).status_code == 403, path
    for method, path, body in (("POST", "", {"name": "x", "kind": "files"}), ("POST", "/1/power", {"action": "stop"}), ("PUT", "/1", {"name": "x"}), ("POST", "/1/files", {"text": "abcdef123456"}), ("POST", "/1/public", {"text": "a.b"}), ("POST", "/cloudflare", {"text": "x"}), ("POST", "/1/cloud", {"action": "owner"})):
        assert adam.request(method, "/api/sites" + path, json=body).status_code == 403, path
    assert adam.put("/api/sites/1/files?batch=abcdef123456&path=index.html", content=b"x").status_code == 403
    assert client(app).get("/api/sites").status_code == 401
    assert [s["name"] for s in c.get("/api/sites").json()["sites"]] == ["Mine"]


def test_a_simple_website(web):
    app, helper, c, tmp, _ = web
    v = c.post("/api/sites", json={"name": "Hello", "kind": "files"}).json()
    assert v["empty"] and v["state"] == "stopped" and v["port"] == 8100
    assert c.post("/api/sites/1/power", json={"action": "start"}).status_code == 409
    assert send(c, 1, {"page.html": b"x"}).status_code == 400            # nothing to open with
    assert not list((tmp / "pool/websites/1").glob("incoming-*"))
    v = send(c, 1, {"index.html": b"<h1>Hi</h1>", "img/a.png": b"png"}).json()
    assert v["state"] == "running" and not v["empty"]
    files = tmp / "pool/websites/1/files"
    assert (files / "img/a.png").read_bytes() == b"png" and stat.S_IMODE(os.stat(files / "index.html").st_mode) == 0o644
    s = setup_of(tmp)
    assert (s["kind"], s["port"], s["host"]) == ("files", 8100, None) and stat.S_IMODE(os.stat(tmp / "pool/websites/1/setup.json").st_mode) == 0o600
    # the next upload takes the place of everything, and a .zip with one folder in it counts as what's inside
    assert send(c, 1, {"site.zip": zipped({"my-site/index.html": "new", "my-site/css/a.css": "a", "__MACOSX/x": "x"}, [("my-site/out", "/etc/passwd")])}).status_code == 200
    assert sorted(p.relative_to(files).as_posix() for p in files.rglob("*")) == ["css", "css/a.css", "index.html"]
    assert ("site-stop", "1") in helper.told
    for bad in ("../x", "a/../../x", "", "x:y"):
        assert c.put("/api/sites/1/files", params={"batch": "abcdef123456", "path": bad}, content=b"x").status_code == 400
    assert c.put("/api/sites/1/files", params={"batch": "../../oops", "path": "x"}, content=b"x").status_code == 400
    assert send(c, 1, {"bad.zip": zipped({"../../evil": "x", "index.html": "x"})}).status_code == 400 and not (tmp / "pool/evil").exists()
    assert send(c, 1, {"bad.zip": b"not a zip"}).status_code == 400 and (files / "index.html").read_text() == "new"
    assert c.get("/api/sites/1/files").json()["count"] == 2
    assert c.delete("/api/sites/1").status_code == 200 and ("site-forget", "1") in helper.told


def test_an_app_and_its_secrets(web):
    app, helper, c, tmp, _ = web
    c.post("/api/sites", json={"name": "Bot", "kind": "app"})
    send(c, 1, {"package.json": b"{}", "index.js": b""})
    env = [{"key": "API_KEY", "value": "hush"}, {"key": "MODE", "value": "fast"}]
    v = c.put("/api/sites/1", json={"env": env, "listen": 3000, "keep": ["/data", " /app/uploads/"], "command": "node index.js"}).json()
    assert v["env"] == [{"key": "API_KEY", "value": "", "hidden": True}, {"key": "MODE", "value": "fast", "hidden": False}] and "hush" not in json.dumps(v)
    v = c.put("/api/sites/1", json={"env": [{"key": "API_KEY", "value": ""}, {"key": "MODE", "value": "slow"}]}).json()
    s = setup_of(tmp)
    assert s["env"] == {"API_KEY": "hush", "MODE": "slow"} and s["keep"] == ["/data", "/app/uploads"] and s["listen"] == 3000
    for bad in ({"listen": 0}, {"keep": ["../x"]}, {"keep": ["/a/b", "/a-b"]}, {"command": "a\nb"}, {"image": "Bad Image"}, {"env": [{"key": "A B", "value": "x"}]}, {"memory": 3}, {"name": ""}):
        assert c.put("/api/sites/1", json=bad).status_code == 400, bad
    c.post("/api/sites", json={"name": "Ghost", "kind": "app", "image": "ghost:5-alpine"})
    assert ("site-start", "2") in helper.told and setup_of(tmp, 2)["image"] == "ghost:5-alpine"


def test_out_on_the_internet(web):
    app, helper, c, tmp, cf = web
    c.post("/api/sites", json={"name": "Hello", "kind": "files"})
    send(c, 1, {"index.html": b"x"})
    public = lambda host, sid=1: c.post(f"/api/sites/{sid}/public", json={"text": host})
    assert public("www.nokaze.example").status_code == 409                  # not connected yet
    assert c.post("/api/sites/cloudflare", json={"text": "x" * 40}).status_code == 502 and not (tmp / "data/cloudflare.json").exists()
    assert c.post("/api/sites/cloudflare", json={"text": "t" * 40}).json() == {"domains": ["nokaze.example"], "on": True}
    assert ("site-tunnel-on", "k" * 60) in helper.told and stat.S_IMODE(os.stat(tmp / "data/cloudflare.json").st_mode) == 0o600
    assert "ttt" not in c.get("/api/sites").text and c.get("/api/sites/cloudflare").json() == {"state": "healthy"}
    for bad in ("evil.example", "a.b.nokaze.example", "nokaze.example.evil.example", "xnokaze.example", "-a.nokaze.example"):
        assert public(bad).status_code == 400, bad
    cf.records.append({"id": "old", "type": "A", "name": "shop.nokaze.example", "content": "192.0.2.9"})
    assert public("shop.nokaze.example").status_code == 409 and len(cf.records) == 1
    assert public("WWW.nokaze.example").json()["host"] == "www.nokaze.example"
    assert cf.records[1]["content"] == "tun-1.cfargotunnel.com" and cf.records[1]["proxied"]
    assert cf.ingress == [{"hostname": "www.nokaze.example", "service": "http://site-1:8080", "originRequest": {}}, {"service": "http_status:404"}]
    assert setup_of(tmp)["host"] == "www.nokaze.example"
    # WordPress only once somebody owns it
    c.post("/api/sites", json={"name": "Blog", "kind": "wordpress"})
    app.state.sites.says = (302, "http://127.0.0.1:8101/wp-admin/install.php")
    assert public("blog.nokaze.example", 2).status_code == 409
    app.state.sites.says = (200, "")
    assert public("www.nokaze.example", 2).status_code == 409 and public("blog.nokaze.example", 2).status_code == 200
    assert cf.ingress[0]["service"] == "http://site-2:80" and len(cf.ingress) == 3
    assert c.delete("/api/sites/1/public").json()["host"] is None and setup_of(tmp)["host"] is None
    assert [r["name"] for r in cf.records] == ["shop.nokaze.example", "blog.nokaze.example"] and len(cf.ingress) == 2
    assert c.delete("/api/sites/cloudflare").status_code == 200
    assert [r["id"] for r in cf.records] == ["old"] and ("DELETE", "/accounts/acc/cfd_tunnel/tun-1", None) in cf.asked and ("site-tunnel-off",) in helper.told
    assert c.get("/api/sites").json()["cloudflare"] is None


def test_it_goes_private_even_when_cloudflare_is_away(web, monkeypatch):
    app, helper, c, tmp, cf = web
    c.post("/api/sites", json={"name": "Hello", "kind": "files"})
    send(c, 1, {"index.html": b"x"})
    c.post("/api/sites/cloudflare", json={"text": "t" * 40})
    c.post("/api/sites/1/public", json={"text": "nokaze.example"})
    monkeypatch.setattr("kuraboshi.cloudflare.API", "http://127.0.0.1:1")
    assert c.delete("/api/sites/1/public").json()["host"] is None and setup_of(tmp)["host"] is None


def test_nokaze_cloud(web):
    app, helper, c, tmp, _ = web
    c.post("/api/sites", json={"name": "Storage", "kind": "cloud"})
    assert send(c, 1, {"x.zip": zipped({"index.html": "x"})}).status_code == 400
    assert send(c, 1, {"nokaze-cloud.zip": zipped({"nokaze-cloud/Dockerfile": "FROM x", "nokaze-cloud/nokaze_cloud/app.py": "", "nokaze-cloud/.env.example": ""})}).status_code == 200
    v = c.put("/api/sites/1", json={"env": [{"key": "CLOUD_NAME", "value": "My Cloud"}, {"key": "STRIPE_KEY", "value": "sk_test_1"}, {"key": "SMTP_HOST", "value": ""}]}).json()
    assert {f["key"]: f["set"] for f in v["fields"]}["STRIPE_KEY"] and "sk_test_1" not in json.dumps(v)
    s = setup_of(tmp)
    assert s["env"]["CLOUD_NAME"] == "My Cloud" and "SMTP_HOST" not in s["env"] and s["env"]["CLOUD_URL"].startswith("http://") and s["keep"] == ["/data", "/files", "/backup"] and s["listen"] == 8800
    assert c.post("/api/sites/1/cloud", json={"action": "owner", "email": "a@b.co"}).json()["link"] == "http://192.0.2.1:8100/reset/abc"
    assert c.get("/api/sites/1/copies").json() == {"copies": None, "night": {}}


def test_nokaze_cloud_is_copied_each_night(web, monkeypatch):
    app, helper, c, tmp, _ = web
    sites, core = app.state.sites, app.state.core
    c.post("/api/sites", json={"name": "Storage", "kind": "cloud"})
    assert c.post("/api/sites/1/copies").status_code == 409           # it has to run to copy itself
    send(c, 1, {"nokaze-cloud.zip": zipped({"Dockerfile": "FROM x", "nokaze_cloud/app.py": ""})})
    asked = lambda: len([t for t in helper.told if t == ("site-night", "1")])
    day = time.mktime((2027, 1, 5, 12, 0, 0, 0, 0, -1))
    now = [day]
    monkeypatch.setattr("kuraboshi.sites.time.time", lambda: now[0])

    def look(hour, **night):
        now[0] = day + (hour - 12) * 3600
        helper.sites["1"]["night"] = night
        helper.told.clear()
        sites.at = 0
        sites.keep_copies()
        return asked()
    monkeypatch.setattr(sites, "answers", lambda s: None)
    assert look(12) == 0                                              # on, but still being built
    monkeypatch.setattr(sites, "answers", lambda s: (200, ""))
    assert look(12) == 1                                              # never copied yet
    assert look(12, doing=True, tried=day) == 0
    assert look(12, tried=day - 3600, error="Full") == 0 and "did not work" in core.q("select text from alerts order by id desc")[0]["text"]
    assert look(12, tried=day - 7 * 3600, error="Full") == 1 and len(core.q("select 1 from alerts")) == 1      # tried again, told once
    assert look(2, at=day - 30 * 3600, tried=day - 30 * 3600) == 0 and look(3, at=day - 30 * 3600, tried=day - 30 * 3600) == 1
    assert look(4, at=day - 9 * 3600, tried=day - 9 * 3600) == 0
    helper.sites["1"]["state"] = "failed"
    assert look(12) == 0
    helper.sites["1"]["state"] = "active"
    sites.at = 0
    assert c.post("/api/sites/1/copies").status_code == 200 and asked() == 1
    assert c.post("/api/sites/1/copies/1234567890").status_code == 400


def test_back_after_a_restart(web):
    app, helper, c, tmp, _ = web
    for n in ("One", "Two"):
        c.post("/api/sites", json={"name": n, "kind": "files"})
    send(c, 1, {"index.html": b"x"}), send(c, 2, {"index.html": b"x"})
    c.post("/api/sites/2/power", json={"action": "stop"})
    helper.sites.clear(), helper.told.clear()
    app.state.sites.keep_running()
    assert [t for t in helper.told if t[0] == "site-start"] == [("site-start", "1")]
    helper.sites["1"]["state"] = "failed"           # one that gave up isn't started again and again
    helper.told.clear(), app.state.sites.keep_running()
    assert not [t for t in helper.told if t[0] == "site-start"]


def test_what_runs_it_trusts_nothing(tmp_path, monkeypatch):
    """kuraboshi-site has full rights, and setup.json comes from a program that doesn't."""
    loader = importlib.machinery.SourceFileLoader("ksite", str(Path(__file__).parent.parent / "installer/kuraboshi-site"))
    ks = importlib.util.module_from_spec(importlib.util.spec_from_loader("ksite", loader))
    loader.exec_module(ks)
    monkeypatch.setattr(ks, "HOME", str(tmp_path))
    monkeypatch.setattr(ks, "remapped", lambda: 100000)
    monkeypatch.setattr(ks.os, "chown", lambda *a: None)
    at = tmp_path / "3"
    (at / "files").mkdir(parents=True)
    good = {"kind": "app", "port": 8102, "memory": 512, "listen": 8080, "env": {"A": "$HOME"}, "keep": ["/data"]}

    def read(**more):
        (at / "setup.json").write_text(json.dumps({**good, **more}))
        return ks.read("3")
    for bad in ({"port": 443}, {"port": "8102"}, {"port": True}, {"memory": 1}, {"kind": "x"}, {"host": "a b.c"}, {"host": "x\n.y.z"}, {"image": "-v/:/x"}, {"image": "a b"}, {"keep": ["/../etc"]}, {"keep": ["/data:/x"]}, {"keep": "/data"},
                {"env": {"A=B": "x"}}, {"env": {"A": 1}}, {"command": "a\nb"}, {"kind": "wordpress", "secret": "$(x)"}):
        with pytest.raises(ks.Trouble):
            read(**bad)
    (at / "files/app.py").write_text("")
    work = tmp_path / "work"
    work.mkdir()
    what = ks.compose("3", read(host="www.nokaze.example"), str(work))
    site = what["services"]["web"]
    assert site["environment"]["A"] == "$$HOME" and site["cap_drop"] == ["ALL"] and "privileged" not in site and "network_mode" not in site
    assert [m["source"] for m in site["volumes"]] == [str(at / "data/data")] and site["labels"]["kura.public"] == "1"
    (at / "files/app.py").unlink()
    with pytest.raises(ks.Trouble):
        ks.compose("3", read(), str(work))
    for number in ("0", "../1", "1/2", "", "x"):
        with pytest.raises(ks.Trouble):
            ks.folder(number)
    os.symlink("/etc", tmp_path / "4")
    with pytest.raises(ks.Trouble):
        ks.folder("4")
    words = [ks.compose("3", read(kind="wordpress", secret="ab" * 20, host="www.nokaze.example"), str(work))["services"][k] for k in ("web", "db")]
    assert "ports" in words[0] and "ports" not in words[1]


def test_kuraboshi_cloud_on_a_pool_of_its_own(web, monkeypatch):
    app, helper, c, tmp, _ = web
    sites, core = app.state.sites, app.state.core
    book = {"pools": [{"id": "main", "name": "Main storage", "health": "ONLINE", "used": 1, "size": 10, "free": 9}], "drives": {}, "sites": {}, "move": {"state": "idle"}}
    asked, plain = [], helper.__class__.__call__

    def call(self, *args, stdin=None):
        if args[0] == "pools":
            return json.loads(json.dumps(book))
        if args[0] == "disks":
            return [{"id": "new-0", "path": "/dev/sdx", "model": "New", "serial": "N0", "size": 4000, "holds": [], "in_use": False, "pool": None, "m2": False,
                     "problem": None, "temp": 40, "warm_temp": None, "health": "Good", "bad_sectors": 0, "hours": 1, "max_temp": None}]
        if args[0] in ("pool-create", "pool-remove", "drive-add", "drive-move", "cloud-add"):
            q = json.loads(stdin)
            asked.append((args[0], q))
            if args[0] == "pool-create":
                book["pools"].append({"id": "1", "name": q["name"], "layout": q["layout"], "for": q.get("for"), "health": "ONLINE", "used": 5, "size": 50, "free": 45})
            if args[0] == "drive-move":
                book["move"] = {"state": "working", "step": "Copying the files", **q}
            if args[0] == "cloud-add":
                if q["name"] == "Broken":
                    raise SystemTrouble("It didn't work.")
                book["sites"][q["key"][5:]] = {"pool": q["pool"], "name": q["name"], "here": True}
            return {"gone": [], "sites": list(book["sites"])} if args[0] == "pool-remove" else {"ok": True}
        return plain(self, *args, stdin=stdin)
    monkeypatch.setattr(helper.__class__, "__call__", call)
    fresh = core.system._cache.clear
    fresh()
    c.post("/api/sites", json={"name": "First", "kind": "cloud"})
    assert c.get("/cloud.svg").headers["content-type"].startswith("image/svg")
    assert asked == [] and c.get("/api/sites/1").json()["place"]["name"] == "Main storage"
    send(c, 1, {"k.zip": zipped({"Dockerfile": "FROM x", "nokaze_cloud/app.py": ""})})
    room = core.storage()["total"]
    made = c.post("/api/pools", json={"name": "Customers", "layout": "single", "disks": ["new-0"], "confirm": "ERASE", "cloud": True})
    assert made.status_code == 200 and asked[-1][1]["for"] == "cloud" and core.storage()["total"] == room
    # no shared drive goes there
    assert c.post("/api/drives", json={"name": "Work", "pool": "1"}).status_code == 409 and c.post("/api/drives/photos/move", json={"pool": "1"}).status_code == 409
    # a new one is made on it, unless it is asked for elsewhere
    assert [p["id"] for p in c.get("/api/sites/pools").json()["pools"]] == ["main", "1"]
    assert c.post("/api/sites", json={"name": "Second", "kind": "cloud"}).json()["place"]["pool"] == "1" and asked[-1] == ("cloud-add", {"key": "site:2", "pool": "1", "name": "Second"})
    assert c.post("/api/sites", json={"name": "Third", "kind": "cloud", "pool": "main"}).json()["place"]["pool"] == "main"
    assert c.post("/api/sites", json={"name": "X", "kind": "cloud", "pool": "7"}).status_code == 409
    n = len(c.get("/api/sites").json()["sites"])
    assert c.post("/api/sites", json={"name": "Broken", "kind": "cloud"}).status_code >= 400
    assert len(c.get("/api/sites").json()["sites"]) == n and not (tmp / "pool/websites/4").exists()
    c.post("/api/sites", json={"name": "Plain", "kind": "files"})
    assert asked[-1][1]["name"] == "Broken" and c.post("/api/sites/4/move", json={"pool": "1"}).status_code == 400
    # the one that was there moves, and nothing disturbs it
    assert c.post("/api/sites/1/move", json={"pool": "main"}).status_code == 400 and c.post("/api/sites/1/move", json={"pool": "9"}).status_code == 409
    v = c.post("/api/sites/1/move", json={"pool": "1"}).json()
    assert asked[-1] == ("drive-move", {"key": "site:1", "to": "1", "name": "First", "on": True}) and (v["state"], v["doing"], v["place"]["to"]) == ("busy", "move", "Customers")
    for r in (c.post("/api/sites/1/power", json={"action": "restart"}), c.put("/api/sites/1", json={"name": "N"}), c.delete("/api/sites/1"), c.post("/api/sites/1/copies"), c.post("/api/sites/1/move", json={"pool": "1"}),
              c.post("/api/sites/2/move", json={"pool": "main"}), send(c, 1, {"k.zip": zipped({"Dockerfile": "FROM x", "nokaze_cloud/app.py": ""})}), c.post("/api/drives/photos/move", json={"pool": "main"})):
        assert r.status_code in (400, 409), r.text
    assert c.get("/api/files", params={"drive": "photos", "path": ""}).status_code == 200
    # cut short: it goes on by itself, and isn't started before that
    before = len(asked)
    sites.keep_running()
    assert len(asked) == before
    book["move"]["state"] = "interrupted"
    fresh(), helper.sites.clear(), helper.told.clear()
    sites.at = 0
    sites.keep_running()
    assert asked[-1] == ("drive-move", {"key": "site:1", "to": "1", "name": "First", "on": True}) and not [t for t in helper.told if t == ("site-start", "1")]
    book["move"] = {"state": "idle", "of": "site:1", "error": "First wasn't moved: no room"}
    fresh()
    assert "no room" in c.get("/api/sites/1").json()["place"]["error"]
    # letting the pool go
    assert c.delete("/api/pools/1", params={"confirm": "ERASE"}).status_code == 409
    book["pools"][1]["missing"], book["sites"]["2"]["here"] = True, False
    fresh()
    core.x("update sites set wanted=1 where id=2")
    assert c.get("/api/sites/2").json()["place"]["here"] is False
    assert c.delete("/api/pools/1", params={"confirm": "ERASE"}).status_code == 200 and core.q("select wanted from sites where id=2")[0]["wanted"] == 0


def test_kuraboshi_cloud_is_found_after_a_new_install(web, monkeypatch):
    """The list of websites is new then, but the files on the pool aren't. Nothing may take their place or erase them."""
    app, helper, c, tmp, _ = web
    sites, core = app.state.sites, app.state.core
    book = {"pools": [{"id": "main", "name": "Main storage", "health": "ONLINE"}, {"id": "1", "name": "Customers", "health": "ONLINE", "for": "cloud"}], "drives": {},
            "sites": {"3": {"pool": "1", "name": "Storage", "here": True}, "9": {"pool": "1", "name": "No folder", "here": True}}, "move": {"state": "idle"}}
    plain = helper.__class__.__call__
    monkeypatch.setattr(helper.__class__, "__call__", lambda self, *a, stdin=None: json.loads(json.dumps(book)) if a[0] == "pools" else plain(self, *a, stdin=stdin))
    core.system._cache.clear()
    home = tmp / "pool/websites/3"
    home.mkdir(parents=True)
    (home / "setup.json").write_text(json.dumps({"kind": "cloud", "port": 8100, "memory": 2048, "env": {"CLOUD_NAME": "Mine", "STRIPE_KEY": "sk_test_1", "CLOUD_URL": "http://x"}}))
    assert c.post("/api/sites", json={"name": "Blog", "kind": "files"}).json()["id"] == 10
    sites.keep_running(), sites.keep_running()
    assert sorted(r["id"] for r in core.q("select id from sites")) == [3, 10]
    v = c.get("/api/sites/3").json()
    assert (v["name"], v["memory"], v["state"], v["port"], v["place"]["pool"]) == ("Storage", 2048, "stopped", 8101, "1") and {"key": "CLOUD_NAME", "label": "Name of the site", "value": "Mine", "hidden": False, "set": True} in v["fields"]
    assert json.loads(core.q("select env from sites where id=3")[0]["env"]) == {"CLOUD_NAME": "Mine", "STRIPE_KEY": "sk_test_1"}
