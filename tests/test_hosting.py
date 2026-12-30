"""Checks for the game hosting edition.  Run:  python -m pytest"""
import io
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from kuraboshi.api import create_app

H = {"X-Kuraboshi": "1"}
PW = "correct horse battery"


def client(app):
    return TestClient(app, headers=H)


@pytest.fixture
def app(tmp_path):
    return create_app(tmp_path, watch_heat=False, edition="hosting")


@pytest.fixture
def owner(app):
    c = client(app)
    assert c.post("/api/setup", json={"name": "Olive", "password": PW}).status_code == 200
    return c


def customer(app, owner, name):
    r = owner.post("/api/users", json={"name": name, "level": "member"})
    c = client(app)
    assert c.post("/api/claim", json={"name": name, "code": r.json()["code"], "password": PW}).status_code == 200
    return c


def make(c, name="World", game="Minecraft", size=8, **more):
    return c.post("/api/h/servers", json={"name": name, "game": game, "size": size, **more})


def test_storage_edition_has_no_hosting(tmp_path):
    c = client(create_app(tmp_path, watch_heat=False))
    c.post("/api/setup", json={"name": "Olive", "password": PW})
    assert c.get("/api/h/servers").status_code == 404
    assert c.get("/api/state").json()["edition"] == "storage"


def test_owner_servers_are_free_and_customers_pay(app, owner):
    riley = customer(app, owner, "Riley")
    mine = make(owner, "Mod testing", flavor="Fabric").json()
    theirs = make(riley, "Survival", size=16).json()
    assert (mine["price"], theirs["price"]) == (0, 24)
    assert mine["running"] and mine["flavor"] == "Fabric" and mine["version"] == "26.1.2"
    assert mine["port"] == 25565 and theirs["port"] == 25566          # no two servers share a port
    m = owner.get("/api/h/overview").json()["memory"]
    assert (m["yours"], m["sold"], m["left"]) == (8, 16, 96)
    assert owner.get("/api/h/customers").json()["customers"][0]["monthly"] == 24


def test_size_rules(app, owner):
    assert make(owner, game="Palworld", size=4).status_code == 400      # needs 8 GB
    assert make(owner, size=5).status_code == 400                       # not a size on offer
    assert make(owner, game="Nope").status_code == 404
    assert make(owner, name="").status_code == 400
    for i in range(3):
        assert make(owner, f"big {i}", size=32).status_code == 200      # 96 of 120 GB
    assert make(owner, "too big", size=32).status_code == 409           # only 24 GB left
    assert make(owner, "fits", size=16).status_code == 200


def test_customers_only_see_their_own(app, owner):
    riley, sam = customer(app, owner, "Riley"), customer(app, owner, "Sam")
    sid = make(riley).json()["id"]
    assert [v["id"] for v in riley.get("/api/h/servers").json()["servers"]] == [sid]
    assert sam.get("/api/h/servers").json()["servers"] == []
    for call in (sam.get(f"/api/h/servers/{sid}"), sam.get(f"/api/h/servers/{sid}/console"),
                 sam.post(f"/api/h/servers/{sid}/power", json={"action": "stop"}),
                 sam.get(f"/api/h/servers/{sid}/backups"), sam.delete(f"/api/h/servers/{sid}")):
        assert call.status_code == 404
    assert owner.get(f"/api/h/servers/{sid}").json()["who"] == "Riley"   # the owner can open any
    for path in ("/api/h/overview", "/api/h/customers"):
        assert riley.get(path).status_code == 403
    assert riley.put("/api/h/games", json={"game": "Rust", "on": False}).status_code == 403


def test_power_and_console(app, owner):
    sid = make(owner).json()["id"]
    c = owner.get(f"/api/h/servers/{sid}/console").json()
    assert c["running"] and "ready" in c["lines"][-1]
    out = owner.post(f"/api/h/servers/{sid}/command", json={"text": "say hello"}).json()
    assert out["lines"][-2:] == ["> say hello", out["lines"][-1]] and "[Server] hello" in out["lines"][-1]
    assert owner.post(f"/api/h/servers/{sid}/power", json={"action": "stop"}).json()["running"] is False
    assert owner.post(f"/api/h/servers/{sid}/command", json={"text": "list"}).status_code == 409
    assert owner.post(f"/api/h/servers/{sid}/power", json={"action": "dance"}).status_code == 400
    assert owner.post(f"/api/h/servers/{sid}/power", json={"action": "start"}).json()["running"] is True


def test_players_arrive_and_can_be_kicked(app, owner):
    sid = make(owner).json()["id"]
    app.state.hosting.runner.up[sid]["since"] -= 45                     # 45 seconds later
    c = owner.get(f"/api/h/servers/{sid}/console").json()
    assert c["players"] == ["BlockyBen", "moss_and_gears"] and c["usage"]["mem"] > 0
    c = owner.post(f"/api/h/servers/{sid}/kick", json={"name": "BlockyBen"}).json()
    assert c["players"] == ["moss_and_gears"] and "kicked" in c["lines"][-1]


def test_games_can_be_hidden_from_customers(app, owner):
    riley = customer(app, owner, "Riley")
    owner.put("/api/h/games", json={"game": "Rust", "on": False})
    assert "Rust" not in [g["name"] for g in riley.get("/api/h/games").json()["games"]]
    assert make(riley, game="Rust").status_code == 404
    assert make(owner, game="Rust").status_code == 200                  # the owner still can


def test_mods(app, owner, tmp_path):
    sid = make(owner, flavor="NeoForge").json()["id"]
    up = lambda name: owner.put(f"/api/h/servers/{sid}/mods/upload", params={"name": name}, content=b"jar bytes")
    assert up("create-6.0.4.jar").status_code == 200
    for bad in ("evil.exe", "../escape.jar", "a/b.jar", ".hidden.jar"):
        assert up(bad).status_code == 400
    assert not (tmp_path / "servers" / "escape.jar").exists()
    assert owner.get(f"/api/h/servers/{sid}").json()["restart_needed"]   # it was running
    mods = owner.post(f"/api/h/servers/{sid}/mods/toggle", json={"name": "create-6.0.4.jar", "on": False}).json()["mods"]
    assert mods == [{"name": "create-6.0.4.jar", "on": False, "size": 9}]
    assert (tmp_path / "servers" / str(sid) / "mods" / "create-6.0.4.jar.disabled").exists()
    owner.post(f"/api/h/servers/{sid}/power", json={"action": "restart"})
    assert not owner.get(f"/api/h/servers/{sid}").json()["restart_needed"]
    assert owner.post(f"/api/h/servers/{sid}/mods/remove", json={"name": "create-6.0.4.jar"}).json()["mods"] == []
    plain = make(owner, "plain").json()["id"]
    assert owner.get(f"/api/h/servers/{plain}/mods").status_code == 409
    # changing the kind makes a backup first
    assert owner.post(f"/api/h/servers/{plain}/kind", json={"flavor": "Fabric", "version": "1.21.1"}).json()["has_mods"]
    assert owner.get(f"/api/h/servers/{plain}/backups").json()["backups"][0]["kind"] == "Before changing kind or version"
    assert owner.post(f"/api/h/servers/{plain}/kind", json={"flavor": "Quilt", "version": "1.21.1"}).status_code == 400


def test_backup_and_restore(app, owner, tmp_path):
    sid = make(owner).json()["id"]
    world = tmp_path / "servers" / str(sid) / "world" / "level.dat"
    world.write_text("day 1")
    bid = owner.post(f"/api/h/servers/{sid}/backups").json()["backups"][0]["id"]
    world.write_text("day 2, the base burned down")
    data = owner.get(f"/api/h/servers/{sid}/backups/{bid}/download").content
    assert zipfile.ZipFile(io.BytesIO(data)).read("world/level.dat") == b"day 1"
    kinds = [b["kind"] for b in owner.post(f"/api/h/servers/{sid}/backups/{bid}/restore").json()["backups"]]
    assert world.read_text() == "day 1" and kinds == ["Before a restore", "Made by you"]
    assert owner.get(f"/api/h/servers/{sid}").json()["running"]          # it comes back up
    assert len(owner.delete(f"/api/h/servers/{sid}/backups/{bid}").json()["backups"]) == 1
    assert owner.post(f"/api/h/servers/{sid}/backups/{bid}/restore").status_code == 404


def test_daily_backups_and_keep(app, owner):
    host = app.state.hosting
    sid = make(owner).json()["id"]
    owner.put(f"/api/h/servers/{sid}/backups/settings", json={"auto": True, "keep": 3})
    day = time.mktime(time.strptime("2026-12-01 05:00", "%Y-%m-%d %H:%M"))
    assert host.run_due_backups(day - 2 * 3600) == 0                    # 3 in the morning: too early
    for n in range(5):
        assert host.run_due_backups(day + n * 86400) == 1
        host.core.x("update backups set at=? where at>?", day + n * 86400, day + 6 * 86400)  # stamp it as that day
    assert host.run_due_backups(day + 4 * 86400 + 600) == 0             # already has today's
    owner.post(f"/api/h/servers/{sid}/backups")
    kinds = [b["kind"] for b in owner.get(f"/api/h/servers/{sid}/backups").json()["backups"]]
    assert kinds.count("Automatic") == 3 and kinds.count("Made by you") == 1
    assert owner.put(f"/api/h/servers/{sid}/backups/settings", json={"auto": True, "keep": 99}).status_code == 400


def test_suspend_and_remove_customer(app, owner, tmp_path):
    riley = customer(app, owner, "Riley")
    sid = make(riley).json()["id"]
    uid = owner.get("/api/h/customers").json()["customers"][0]["id"]
    owner.post(f"/api/h/customers/{uid}/suspend", json={"on": True})
    assert riley.get(f"/api/h/servers/{sid}").json()["running"] is False
    assert riley.post(f"/api/h/servers/{sid}/power", json={"action": "start"}).status_code == 403
    assert make(riley, "another").status_code == 403
    owner.post(f"/api/h/customers/{uid}/suspend", json={"on": False})
    assert riley.post(f"/api/h/servers/{sid}/power", json={"action": "start"}).json()["running"]
    assert owner.post("/api/h/customers/1/suspend", json={"on": True}).status_code == 404   # not the owner
    owner.delete(f"/api/users/{uid}")
    assert not (tmp_path / "servers" / str(sid)).exists()
    assert owner.get("/api/h/overview").json()["servers"] == 0


def test_delete_server_and_restart_of_the_system(app, owner, tmp_path):
    a, b = make(owner, "keeps running").json()["id"], make(owner, "stopped").json()["id"]
    owner.post(f"/api/h/servers/{b}/power", json={"action": "stop"})
    again = client(create_app(tmp_path, watch_heat=False, edition="hosting"))   # the system starts again
    again.post("/api/login", json={"name": "Olive", "password": PW})
    assert again.get(f"/api/h/servers/{a}").json()["running"] and not again.get(f"/api/h/servers/{b}").json()["running"]
    owner.post(f"/api/h/servers/{a}/backups")
    assert owner.delete(f"/api/h/servers/{a}").status_code == 200
    assert not (tmp_path / "servers" / str(a)).exists() and not (tmp_path / "server-backups" / str(a)).exists()
    assert owner.get(f"/api/h/servers/{a}").status_code == 404
