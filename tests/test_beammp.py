"""Checks for BeamMP servers, with a stand-in for the helper. The real program is
downloaded and run in a virtual PC (ci/vm-test.py)."""
import io
import json
import os
import socket
import struct
import sys
import threading
import time
import zipfile

import pytest

from kuraboshi import beammp
from test_devices import client, person
from test_linux import PW
from test_minecraft import make, rig      # noqa: F401

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="servers only run on Linux")
KEY = "1a2b3c4d-1111-2222-3333-444455556666"
BASE = "/api/h/servers/1"


@pytest.fixture
def beam(rig, monkeypatch):     # noqa: F811
    app, helper, c, tmp = rig
    app.state.hosting.fetch_beammp = lambda: {"3.9.3": "ab" * 32, "3.9.2": ""}
    monkeypatch.setattr("kuraboshi.beammp.ask", lambda port, timeout=1: {"online": 2, "max": 8, "names": ["Neo", "guest12"]})

    def new(**more):
        return c.post("/api/h/servers", json={"name": "Friday drive", "game": "BeamMP", "size": 1, "key": KEY, **more})
    return app, helper, c, tmp / "pool" / "minecraft" / "1", new


def zipped(**files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, text in files.items():
            z.writestr(name.replace("__", "/"), text)
    return out.getvalue()


def names(c):
    return [(m["kind"], m["name"], m["on"]) for m in c.get(BASE + "/mods").json()["mods"]]


def test_making_one(beam):
    app, helper, c, place, new = beam
    assert new(key="").status_code == 400 and new(key="short").status_code == 400 and new(size=6).status_code == 400
    assert new(settings={"map": "/etc/passwd"}).status_code == 400 and new(settings={"port": "1"}).status_code == 400
    v = new(settings={"map": "/levels/utah/info.json", "private": "false", "max-players": "12"}).json()
    assert (v["game"], v["version"], v["port"], v["state"], v["players"], v["has_mods"]) == ("BeamMP", "3.9.3", 30814, "running", 2, True), v
    assert v["address"].endswith(":30814") and ("game-start", "1", "1", "0") in helper.calls
    setup = json.loads((place / "setup.json").read_text())
    assert setup["game"] == "BeamMP" and setup["digest"] == "ab" * 32 and setup["settings"]["map"] == "/levels/utah/info.json"
    env = beammp.environment(setup["settings"], setup["port"], KEY)
    assert env["BEAMMP_NAME"] == "Friday drive" and env["BEAMMP_PRIVATE"] == "false" and env["BEAMMP_MAX_PLAYERS"] == "12" and all(env.values())
    # The next one needs a key of its own, and gets the next port. Minecraft keeps to its own.
    assert new().status_code == 409 and new(key=KEY[:-1] + "7").json()["port"] == 30815
    assert make(c).json()["port"] == 25565


def test_the_key_stays_secret(beam):
    app, helper, c, place, new = beam
    new()
    assert (place / "key").read_text() == KEY and (place / "key").stat().st_mode & 0o777 == 0o600
    seen = [c.get(p).text for p in ("/api/h/servers", BASE, BASE + "/settings", BASE + "/console", "/api/h/games")]
    assert not any(KEY in t for t in seen) and c.get(BASE + "/settings").json()["key_end"] == "6666"
    assert KEY not in (place / "setup.json").read_text() and KEY not in str(helper.calls)
    c.post(BASE + "/backups")
    with zipfile.ZipFile(next((place.parents[1]).rglob("*.zip"))) as z:
        assert not any(KEY.encode() in z.read(n) for n in z.namelist())
    other = "ffffffff-1111-2222-3333-444455556666"
    assert c.put(BASE + "/settings", json={"key": "nope"}).status_code == 400
    assert c.put(BASE + "/settings", json={"key": other, "max-cars": "3"}).json()["max-cars"] == "3"
    assert c.get(BASE).json()["restart_needed"]
    c.post(BASE + "/power", json={"action": "restart"})
    assert (place / "key").read_text() == other


def test_mods_and_plugins(beam):
    app, helper, c, place, new = beam
    new()
    up = lambda name, kind, data: c.put(f"{BASE}/mods/upload", params={"name": name, "kind": kind}, content=data)
    assert up("track.zip", "mod", zipped(levels__my_track__info_json="x")).status_code == 200
    assert up("map.zip", "mod", zipped(**{"levels/Night City/info.json": "{}"})).status_code == 200
    assert ["/levels/Night City/info.json", "Night City, from your mods"] in c.get(BASE + "/settings").json()["maps"]
    assert c.put(BASE + "/settings", json={"map": "/levels/Night City/info.json"}).status_code == 200
    for name, kind, data in (("x.exe", "mod", b""), ("../x.zip", "mod", zipped(a="b")), ("x.zip", "mod", b"not a zip"), ("x.zip", "plugin", zipped(a="b")), ("x.zip", "other", zipped(a="b")),
                             ("x.zip", "plugin", zipped(**{"a/main.lua": "", "a/../../../evil.lua": ""}))):
        assert up(name, kind, data).status_code == 400, name
    up("Hello.lua", "plugin", b"print(1)")
    up("loose.zip", "plugin", zipped(**{"main.lua": "", "data/x.json": "{}"}))
    up("repo-main.zip", "plugin", zipped(**{"Admin-main/main.lua": "", "Admin-main/lib/x.lua": "", "Admin-main/README.md": ""}))
    up("all.zip", "plugin", zipped(**{"Pack/Resources/Client/cars.zip": "PK", "Pack/Resources/Server/Race/main.lua": "", "Pack/README.txt": ""}))
    assert names(c) == [("mod", "cars.zip", True), ("mod", "map.zip", True), ("mod", "track.zip", True)] + [("plugin", n, True) for n in ("Admin-main", "Hello", "loose", "Race")]
    server = place / "server" / "Resources" / "Server"
    assert (server / "Hello" / "Hello.lua").is_file() and (server / "loose" / "data" / "x.json").is_file() and (server / "Admin-main" / "lib" / "x.lua").is_file()
    for name, kind in (("map.zip", "mod"), ("Race", "plugin")):
        assert c.post(BASE + "/mods/toggle", json={"name": name, "kind": kind, "on": False}).status_code == 200
    assert not (server / "Race").exists() and ("plugin", "Race", False) in names(c) and "Night City" not in str(c.get(BASE + "/settings").json()["maps"])
    c.post(BASE + "/mods/toggle", json={"name": "Race", "kind": "plugin", "on": True})
    assert (server / "Race" / "main.lua").is_file()
    for name, kind in (("Race", "plugin"), ("map.zip", "mod")):
        assert c.post(BASE + "/mods/remove", json={"name": name, "kind": kind}).status_code == 200
    assert c.post(BASE + "/mods/remove", json={"name": "Race", "kind": "plugin"}).status_code == 404
    assert c.post(BASE + "/mods/remove", json={"name": "../..", "kind": "plugin"}).status_code == 400


def test_a_plugin_cant_lead_it_astray(beam, tmp_path):
    app, helper, c, place, new = beam
    new()
    away = tmp_path / "away"
    away.mkdir()
    (away / "mine.zip").write_bytes(zipped(a="b"))
    client_ = place / "server" / "Resources" / "Client"
    os.symlink(away / "mine.zip", client_ / "linked.zip")
    assert names(c) == []
    (client_ / "linked.zip").unlink()
    client_.rmdir()
    os.symlink(away, client_)
    assert c.get(BASE + "/mods").status_code == 409
    assert c.put(BASE + "/mods/upload", params={"name": "x.zip", "kind": "mod"}, content=zipped(a="b")).status_code == 409
    assert c.post(BASE + "/mods/remove", json={"name": "mine.zip", "kind": "mod"}).status_code == 409
    assert [p.name for p in away.iterdir()] == ["mine.zip"]


def test_console_and_what_is_only_minecrafts(beam):
    app, helper, c, place, new = beam
    new()
    c.post(BASE + "/kick", json={"name": "guest12"})
    assert helper.said[-1] == "kick guest12" and c.post(BASE + "/kick", json={"name": "a b"}).status_code == 400
    assert c.post(BASE + "/players", json={"name": "Neo", "action": "op"}).status_code == 409
    helper.lines[:] = ["[x] [INFO] BeamMP Server v3.9.3", "[x] [ERROR] Backend REFUSED the auth key. Reason: no"]
    assert "didn't accept the key" in c.get(BASE + "/console").json()["trouble"]
    helper.lines += ["[x] [INFO] BeamMP Server v3.9.3", "[x] [INFO] Authenticated! Hi"]
    assert c.get(BASE + "/console").json()["trouble"] == ""
    # It ends without an error when something is wrong, which must not look like being told to stop.
    helper.games["1"].update(state="inactive", sub="dead")
    app.state.hosting.runner.asked.clear()
    assert c.get(BASE).json()["state"] == "failed"
    c.post(BASE + "/power", json={"action": "start"})
    c.post(BASE + "/command", json={"text": "exit"})
    assert c.get(BASE).json()["state"] == "stopped" and "exit" not in helper.said


def test_changing_version(beam):
    app, helper, c, place, new = beam
    new()
    assert c.post(BASE + "/kind", json={"flavor": "BeamMP", "version": "1.0.0"}).status_code == 400
    assert c.post(BASE + "/kind", json={"flavor": "BeamMP", "version": "3.9.2"}).json()["version"] == "3.9.2"
    c.post(BASE + "/power", json={"action": "restart"})
    setup = json.loads((place / "setup.json").read_text())
    assert (setup["version"], setup["digest"]) == ("3.9.2", "")


def test_backups(beam):
    app, helper, c, place, new = beam
    new()
    host = app.state.hosting
    c.put(BASE + "/mods/upload", params={"name": "Hi.lua", "kind": "plugin"}, content=b"one")
    (place / "server" / "BeamMP-Server").write_text("program")
    noon = time.mktime((2030, 1, 2, 12, 0, 0, 0, 0, -1))
    app.state.core.x("update servers set created=?", noon - 30 * 3600)
    lua = place / "server" / "Resources" / "Server" / "Hi" / "Hi.lua"

    def aged(when):
        for p in [*(place / "server").rglob("*"), place / "server"]:
            os.utime(p, (when, when))
    aged(noon - 40 * 3600)
    assert host.run_due_backups(noon) == 0          # nothing new, so nothing is kept twice
    os.utime(lua, (noon - 3600, noon - 3600))
    assert host.run_due_backups(noon + 60) == 0     # it looks once an hour
    assert host.run_due_backups(noon + 4000) == 1
    bid = c.get(BASE + "/backups").json()["backups"][0]["id"]
    lua.write_text("two")
    assert c.post(f"{BASE}/backups/{bid}/restore").status_code == 200
    assert lua.read_text() == "one" and (place / "server" / "BeamMP-Server").is_file() and not (place / "server" / "eula.txt").exists()
    # One from another PC: the folder may be zipped by itself or inside another.
    c.put(BASE + "/backups/upload", content=zipped(**{"Resources/Server/New/main.lua": "x"}))
    bid = next(b["id"] for b in c.get(BASE + "/backups").json()["backups"] if b["kind"] == "Uploaded")
    assert c.post(f"{BASE}/backups/{bid}/restore").status_code == 200 and names(c) == [("plugin", "New", True)]
    c.put(BASE + "/backups/upload", content=zipped(**{"world/level.dat": "x"}))
    bid = next(b["id"] for b in c.get(BASE + "/backups").json()["backups"] if b["kind"] == "Uploaded")
    assert c.post(f"{BASE}/backups/{bid}/restore").status_code == 400 and names(c) == [("plugin", "New", True)] and c.get(BASE).json()["running"]


def test_others_and_deleting(beam):
    app, helper, c, place, new = beam
    new()
    person(app, c, "Sam")
    sam = client(app)
    sam.post("/api/login", json={"name": "Sam", "password": PW})
    c.put("/api/levels", json={"perm": "minecraft", "level": "member", "on": True})
    for path in ("", "/settings", "/mods", "/console"):
        assert sam.get(BASE + path).status_code == 404
    assert c.delete(BASE).status_code == 200 and not app.state.core.q("select * from server_beam")
    assert new().status_code == 200         # and its key can be used again


def test_one_list_failing_leaves_the_other(beam):
    app, helper, c, place, new = beam

    def broken():
        raise OSError("no internet")
    app.state.hosting.fetch_versions = broken
    app.state.hosting._versions.clear()
    minecraft, beam_ = c.get("/api/h/games").json()["games"]
    assert "problem" in minecraft and beam_["versions"] == ["3.9.3", "3.9.2"] and [z["gb"] for z in beam_["sizes"]] == [1, 2, 4]


def test_asking_who_is_online_and_versions(monkeypatch):
    door = socket.create_server(("127.0.0.1", 0))

    def answer():
        with door.accept()[0] as s:
            assert s.recv(1) == b"I"
            text = json.dumps({"players": "1", "maxplayers": "8", "playerslist": "Neo;"}).encode()
            s.sendall(struct.pack("<i", len(text)) + text)
    threading.Thread(target=answer, daemon=True).start()
    assert beammp.ask(door.getsockname()[1]) == {"online": 1, "max": 8, "names": ["Neo"]}
    asset = {"name": beammp.PROGRAM, "digest": "sha256:" + "0" * 64}
    monkeypatch.setattr(beammp, "fetch_json", lambda url: [{"tag_name": "v3.9.3", "assets": [asset]}, {"tag_name": "v3.10.0", "assets": [asset]}, {"tag_name": "v4.0.0", "prerelease": True, "assets": [asset]},
                                                           {"tag_name": "v3.8.0", "assets": []}])
    assert list(beammp.available()) == ["3.10.0", "3.9.3"]

    def refused(url):
        raise OSError("rate limit exceeded")
    monkeypatch.setattr(beammp, "fetch_json", refused)
    monkeypatch.setattr(beammp, "latest", lambda: "3.9.3")
    assert beammp.available() == {"3.9.3": ""}
    monkeypatch.setattr(beammp, "fetch", lambda url, limit=0: b"\x7fELF and more")
    with pytest.raises(ValueError):
        beammp.program("3.9.3", "0" * 64)
