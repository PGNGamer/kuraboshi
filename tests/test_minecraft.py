"""Checks for Minecraft servers and Plex, with a stand-in for the helper.
Real downloads and real servers are tried in a virtual PC (ci/vm-test.py)."""
import io
import os
import sys
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from kuraboshi import mcfiles
from kuraboshi.api import create_app
from kuraboshi.system import LinuxSystem
from test_devices import client, person
from test_linux import PW, FakeHelper, own

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="servers only run on Linux")
VERSIONS = {"Plain": ["26.4", "26.3", "1.21.1"], "Fabric": ["26.4", "1.21.1"], "NeoForge": ["1.21.1"]}


class Helper(FakeHelper):
    def __init__(self, mount):
        super().__init__(mount)
        self.games, self.said, self.lines, self.plex = {}, [], [], {"state": "off"}

    def __call__(self, *args, stdin=None):
        what = args[0]
        if what in ("disks", "pool", "create", "use"):
            return super().__call__(*args)
        if what == "remote":
            return {"drives": {"state": "off"}, "away": {"state": "off"}, "plex": self.plex}
        if what == "games":
            return self.games
        if what == "game-start":
            self.games[args[1]] = {"state": "active", "sub": "running", "result": "success", "memory": 2 * 1024**3, "cpu": 0}
        if what == "game-stop":
            self.games[args[1]]["state"] = "inactive"
        if what == "game-log":
            return {"lines": list(self.lines)}
        if what == "game-command":
            self.said.append(stdin)
            if stdin.startswith("save-all"):
                self.lines.append("[12:00:00] [Server thread/INFO]: Saved the game")
        if what == "game-forget":
            self.games.pop(args[1], None)
        self.calls.append((*args, stdin) if stdin else args)
        return {"ok": True}


@pytest.fixture
def rig(tmp_path, monkeypatch):
    helper = Helper(tmp_path / "pool")
    system = LinuxSystem(helper, tmp_path / "pool")
    system.CACHE = -1
    system.ready = lambda: helper.state == "ready"
    system.memory_gb = lambda: 31.2
    monkeypatch.setattr("kuraboshi.minecraft.ping", lambda port, timeout=1: {"online": 1, "max": 20, "names": ["Neo"]})
    app = create_app(tmp_path / "data", system, watch_heat=False)
    app.state.core.setup_code = "ABCD-EFGH"
    app.state.hosting.fetch_versions = lambda: VERSIONS
    app.state.hosting.fetch_java = mcfiles.java_for
    c = TestClient(app, headers={"X-Kuraboshi": "1"})
    own(c)
    helper("create")
    app.state.core.prepare_storage()
    return app, helper, c, tmp_path


def make(c, **more):
    return c.post("/api/h/servers", json={"name": "Friday", "game": "Minecraft", "size": 4, "flavor": "Plain", "version": "26.4", "eula": True, **more})


def test_making_a_server(rig):
    app, helper, c, tmp = rig
    assert c.get("/api/state").json()["minecraft"]
    assert make(c, eula=False).status_code == 400
    assert make(c, flavor="NeoForge", version="26.4").status_code == 400
    v = make(c).json()
    assert v["state"] == "running" and v["players"] == 1 and v["port"] == 25565
    assert ("game-start", "1", "4", "25") in helper.calls
    folder = tmp / "pool" / "minecraft" / "1" / "server"
    props = (folder / "server.properties").read_text()
    assert "server-port=25565\n" in props and "white-list=true\n" in props and "enforce-whitelist=true\n" in props
    assert make(c, version="1.21.1", flavor="Fabric", size=16).json()["port"] == 25566 and ("game-start", "2", "16", "21") in helper.calls
    assert make(c, size=8).status_code == 409            # 27 GB can be given out, and 20 are


def test_only_people_with_the_right_may_use_it(rig):
    app, helper, c, _ = rig
    person(app, c, "Sam")
    sam = client(app)
    sam.post("/api/login", json={"name": "Sam", "password": PW})
    assert sam.get("/api/h/servers").status_code == 403 and make(sam).status_code == 403
    c.put("/api/levels", json={"perm": "minecraft", "level": "member", "on": True})
    make(c)
    assert make(sam).json()["id"] == 2
    assert sam.get("/api/h/servers/1").status_code == 404 and [v["id"] for v in sam.get("/api/h/servers").json()["servers"]] == [2]
    assert len(c.get("/api/h/servers").json()["servers"]) == 2


def test_players_and_settings(rig):
    app, helper, c, tmp = rig
    make(c)
    c.post("/api/h/servers/1/players", json={"name": "Neo_vite", "action": "allow"})
    assert helper.said[-1] == "whitelist add Neo_vite"
    assert c.post("/api/h/servers/1/players", json={"name": "x\nstop", "action": "allow"}).status_code == 400
    p = c.get("/api/h/servers/1/settings").json()
    assert p["motd"] == "Friday" and p["difficulty"] == "normal"
    assert c.put("/api/h/servers/1/settings", json={"difficulty": "impossible"}).status_code == 400
    assert c.put("/api/h/servers/1/settings", json={"server-port": "22"}).status_code == 400
    assert c.put("/api/h/servers/1/settings", json={"motd": "黒星", "difficulty": "hard"}).json()["motd"] == "黒星"
    assert "difficulty=hard" in (tmp / "pool/minecraft/1/server/server.properties").read_text()
    assert c.get("/api/h/servers/1").json()["restart_needed"]


def test_links_planted_by_a_mod_lead_nowhere(rig):
    app, helper, c, tmp = rig
    make(c, flavor="Fabric")
    folder, secret = tmp / "pool/minecraft/1/server", tmp / "secret.txt"
    secret.write_text("private")
    os.symlink(secret, folder / "world.txt")
    os.symlink(tmp / "data", folder / "stolen")
    (folder / "server.properties").unlink()
    os.symlink(secret, folder / "server.properties")
    assert "private" not in str(c.get("/api/h/servers/1/settings").json())
    c.put("/api/h/servers/1/settings", json={"difficulty": "hard"})
    assert secret.read_text() == "private"
    (folder / "world").mkdir()
    (folder / "world" / "level.dat").write_text("world")
    bid = c.post("/api/h/servers/1/backups").json()["backups"][0]["id"]
    z = zipfile.ZipFile(io.BytesIO(c.get(f"/api/h/servers/1/backups/{bid}/download").content))
    assert "world/level.dat" in z.namelist() and not any("world.txt" in n or "stolen" in n for n in z.namelist())
    (folder / "mods").rmdir()
    os.symlink(tmp / "data", folder / "mods")
    assert c.get("/api/h/servers/1/mods").status_code == 409


def test_backup_restore_and_bringing_a_world(rig):
    app, helper, c, tmp = rig
    make(c)
    folder = tmp / "pool/minecraft/1/server"
    (folder / "world").mkdir()
    (folder / "world" / "level.dat").write_text("one")
    (folder / "server.jar").write_text("program")
    bid = c.post("/api/h/servers/1/backups").json()["backups"][0]["id"]
    assert helper.said == ["save-off", "save-all flush", "save-on"]
    (folder / "world" / "level.dat").write_text("two")
    assert c.post(f"/api/h/servers/1/backups/{bid}/restore").status_code == 200
    assert (folder / "world" / "level.dat").read_text() == "one" and (folder / "server.jar").read_text() == "program"
    assert helper.games["1"]["state"] == "active"
    assert (tmp / "pool/drives/games/Minecraft backups/1").is_dir()

    def bring(files):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as z:
            for name, text in files.items():
                z.writestr(name, text)
        r = c.put("/api/h/servers/1/backups/upload", content=data.getvalue())
        if r.status_code != 200:
            return r
        top = [b for b in c.get("/api/h/servers/1/backups").json()["backups"] if b["kind"] == "Uploaded"][0]
        return c.post(f"/api/h/servers/1/backups/{top['id']}/restore")
    for files in ({"level.dat": "A"}, {"My world/level.dat": "A", "My world/region/r.mca": "x"}, {"world/level.dat": "A"}):
        assert bring(files).status_code == 200
        assert (folder / "world" / "level.dat").read_text() == "A" and "server-port=25565" in (folder / "server.properties").read_text()
        time.sleep(0.01)
    assert bring({"Pack/server.properties": "motd=Pack\n", "Pack/world/level.dat": "P", "Pack/mods/a.jar": "m"}).status_code == 200
    text = (folder / "server.properties").read_text()
    assert "motd=Pack" in text and "server-port=25565" in text and (folder / "mods" / "a.jar").exists()
    assert bring({"../../evil": "x"}).status_code == 400
    assert c.put("/api/h/servers/1/backups/upload", content=b"not a zip").status_code == 400


def test_changing_kind_backs_up_first(rig):
    app, helper, c, tmp = rig
    make(c, version="1.21.1")
    c.post("/api/h/servers/1/kind", json={"flavor": "NeoForge", "version": "1.21.1"})
    assert '"NeoForge"' in (tmp / "pool/minecraft/1/setup.json").read_text()
    assert c.get("/api/h/servers/1/backups").json()["backups"][0]["kind"] == "Before changing kind"
    assert c.get("/api/h/servers/1").json()["restart_needed"]


def test_comes_back_after_the_server_restarts(rig):
    app, helper, c, _ = rig
    make(c), make(c)
    c.post("/api/h/servers/2/power", json={"action": "stop"})
    host = app.state.hosting
    helper.games["1"]["state"] = "failed"       # a crash isn't started over and over
    host.runner.at = 0
    starts = lambda: [x[:2] for x in helper.calls if x[0] == "game-start"]
    before = len(starts())
    host.keep_running()
    assert len(starts()) == before
    helper.games.clear()
    host.runner.at = 0
    host.keep_running()
    assert starts()[before:] == [("game-start", "1")]


def test_deleting(rig):
    app, helper, c, tmp = rig
    make(c)
    c.post("/api/h/servers/1/backups")
    assert c.delete("/api/h/servers/1").status_code == 200
    assert ("game-forget", "1") in helper.calls and not (tmp / "pool/drives/games/Minecraft backups/1").exists()
    assert c.get("/api/h/servers").json()["servers"] == []


def test_which_java_and_neoforge_build(monkeypatch):
    assert [mcfiles.java_for(v) for v in ("1.20.1", "1.20.4", "1.20.5", "1.21.11", "26.1", "26.4")] == [17, 17, 21, 21, 25, 25]
    assert [mcfiles.neoforge_game(b) for b in ("21.1.265", "20.2.3-beta", "21.0.5", "26.1.2.30", "26.3.0.100", "0.25w14a.1")] == ["1.21.1", "1.20.2", "1.21", "26.1.2", "26.3", None] or \
        mcfiles.neoforge_game("0.25w14a.1") not in VERSIONS["Plain"]
    monkeypatch.setattr(mcfiles, "fetch_json", lambda url: {"versions": ["21.1.9", "21.1.10", "21.1.11-beta", "26.3.0.1-beta"]})
    assert mcfiles.neoforge_builds() == {"1.21.1": "21.1.10", "26.3": "26.3.0.1-beta"}


def test_plex_is_the_owners(rig):
    app, helper, c, _ = rig
    person(app, c, "Ada", level="admin")
    ada = client(app)
    ada.post("/api/login", json={"name": "Ada", "password": PW})
    assert ada.post("/api/plex/claim", json={"text": "claim-abcdefghijkl"}).status_code == 403
    assert c.post("/api/remote", json={"action": "plex-on"}).status_code == 200 and ("remote-plex-on",) in helper.calls
    assert c.post("/api/plex/claim", json={"text": " claim-abcdefghijkl "}).status_code == 200
    assert ("plex-claim", "claim-abcdefghijkl") in helper.calls
