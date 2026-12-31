"""Checks for more than one pool. Real pools, power cuts and lost drives are tried
in a virtual PC (ci/vm-test.py)."""
import json
import shutil

import pytest

from test_devices import client, person
from test_linux import PW
from test_minecraft import rig  # noqa: F401


@pytest.fixture
def pools(rig):  # noqa: F811
    app, helper, c, tmp = rig
    plain = helper.__class__.__call__

    class Pools(helper.__class__):
        book = {"pools": [{"id": "main", "name": "Main storage", "health": "ONLINE", "used": 1, "size": 10}], "drives": {}, "move": {"state": "idle"}}
        asked = []

        def __call__(self, *args, stdin=None):
            if args[0] == "pools":
                return json.loads(json.dumps(self.book))
            if args[0] == "disks":
                return [{**d, "in_use": True, "pool": "kura", "m2": False} for d in plain(self, *args)] + [
                    {"id": f"new-{i}", "path": f"/dev/sdx{i}", "model": "New", "serial": f"N{i}", "size": 4000 * 10**9, "holds": [], "in_use": False, "pool": None, "m2": False,
                     "problem": None, "temp": 40, "warm_temp": None, "health": "Good", "bad_sectors": 0, "hours": 1, "max_temp": None} for i in range(2)]
            if args[0].startswith(("pool-", "drive-")):
                q = json.loads(stdin)
                self.asked.append((args[0], q))
                home = tmp / "pool" / "drives" / q.get("key", "-")
                if args[0] == "pool-create":
                    self.book["pools"].append({"id": "1", "name": q["name"], "layout": q["layout"], "health": "ONLINE", "used": 5, "size": 50})
                if args[0] == "drive-add":
                    home.mkdir()
                    self.book["drives"][q["key"]] = {"pool": q["pool"], "name": q["name"], "here": True}
                if args[0] == "drive-move":
                    self.book["move"] = {"state": "working", **q}
                if args[0] == "drive-remove":
                    shutil.rmtree(home)
                    del self.book["drives"][q["key"]]
                if args[0] == "pool-remove":
                    gone = [k for k, d in self.book["drives"].items() if d["pool"] == q["pool"]]
                    for k in gone:
                        del self.book["drives"][k]
                    self.book["pools"] = [p for p in self.book["pools"] if p["id"] != q["pool"]]
                    return {"gone": gone}
                return {"ok": True}
            return plain(self, *args, stdin=stdin)
    helper.__class__ = Pools
    Pools.book = json.loads(json.dumps(Pools.book))
    Pools.asked = []
    return app, helper, c, tmp


def make(c, **more):
    return c.post("/api/pools", json={"name": "Archive", "layout": "mirror", "disks": ["new-0", "new-1"], "confirm": "ERASE", **more})


def put(c, drive, path, data=b"x"):
    return c.put("/api/files/upload", params={"drive": drive, "path": path}, content=data)


def test_making_a_pool_and_a_shared_drive(pools):
    app, helper, c, tmp = pools
    for bad in ({"confirm": ""}, {"disks": ["wwn-0"]}, {"disks": []}, {"layout": "raid0"}, {"name": ""}, {"name": "<b>"}, {"name": "main storage"}):
        assert make(c, **bad).status_code == 400, bad
    assert helper.asked == []
    assert make(c).status_code == 200 and make(c).status_code == 400
    r = c.post("/api/drives", json={"name": "Work & Taxes", "pool": "1"})
    assert r.json() == {"key": "work-taxes"}
    assert c.post("/api/drives", json={"name": "Plex", "pool": "1"}).status_code == 400
    assert c.post("/api/drives", json={"name": "X", "pool": "7"}).status_code == 409
    assert "Work & Taxes" in [d["name"] for d in c.get("/api/drives").json()["drives"]]
    # the room on every pool counts, except the fast one
    real = app.state.core.storage()
    helper.book["pools"].append({"id": "fast", "name": "Fast space", "health": "ONLINE", "used": 7, "size": 70})
    app.state.core.system._cache.clear()
    assert app.state.core.storage()["total"] == real["total"]


def test_trash_and_uploads_stay_on_the_same_pool(pools):
    app, helper, c, tmp = pools
    make(c)
    c.post("/api/drives", json={"name": "Work", "pool": "1"})
    home, main_bin = tmp / "pool/drives/work", tmp / "pool/trash"
    assert put(c, "work", "a.txt").status_code == 200
    c.post("/api/files/delete", json={"drive": "work", "path": "a.txt"})
    assert len(list((home / ".kura-store/trash").iterdir())) == 1 and list(main_bin.iterdir()) == []
    assert c.get("/api/files", params={"drive": "work", "path": ""}).json()["entries"] == []
    assert c.get("/api/files", params={"drive": "work", "path": ".kura-store"}).status_code == 400
    # what was put in the main bin before a move is still found
    put(c, "photos", "b.txt", b"b")
    c.post("/api/files/delete", json={"drive": "photos", "path": "b.txt"})
    helper.book["drives"]["photos"] = {"pool": "1", "name": "Photos", "here": True}
    for item in c.get("/api/trash").json()["items"]:
        assert c.post(f"/api/trash/{item['id']}/restore").status_code == 200
    assert (home / "a.txt").exists() and (tmp / "pool/drives/photos/b.txt").read_bytes() == b"b"


def test_a_missing_pool_only_stops_its_own_drives(pools):
    app, helper, c, tmp = pools
    make(c)
    c.post("/api/drives", json={"name": "Work", "pool": "1"})
    put(c, "work", "a.txt"), put(c, "plex", "f.mkv")
    c.post("/api/files/delete", json={"drive": "work", "path": "a.txt"})
    helper.book["drives"]["work"]["here"] = False
    helper.book["pools"][1] = {"id": "1", "name": "Archive", "missing": True}
    assert c.get("/api/files", params={"drive": "work", "path": ""}).status_code == 503 and put(c, "work", "b.txt").status_code == 503
    assert c.get("/api/files", params={"drive": "plex", "path": ""}).status_code == 200
    assert [d["away"] for d in c.get("/api/drives").json()["drives"] if d["key"] == "work"] == [True]
    c.post("/api/trash/empty")
    assert len(c.get("/api/trash").json()["items"]) == 1                    # can't be seen now, so it isn't forgotten
    assert "work" not in [s["key"] for s in app.state.core.share_plan()["shares"]]
    app.state.core.check_pool()
    assert any("Archive has a problem" in e["text"] for e in c.get("/api/health").json()["events"])
    # given up: its shared drives go with it
    assert c.delete("/api/pools/1").status_code == 400
    assert c.delete("/api/pools/1", params={"confirm": "ERASE"}).status_code == 200
    assert "work" not in [d["key"] for d in c.get("/api/drives").json()["drives"]] and c.get("/api/trash").json()["items"] == []


def test_moving_a_drive(pools):
    app, helper, c, tmp = pools
    make(c)
    assert c.post("/api/drives/plex/move", json={"pool": "main"}).status_code == 400
    assert c.post("/api/drives/plex/move", json={"pool": "3"}).status_code == 409
    assert c.post("/api/drives/plex/move", json={"pool": "1"}).status_code == 200
    assert put(c, "plex", "x.mkv").status_code == 503 and put(c, "nokaze", "x.txt").status_code == 200
    assert c.post("/api/drives/photos/move", json={"pool": "1"}).status_code == 409
    helper.book["move"]["state"] = "interrupted"
    app.state.core.system._cache.clear()
    assert c.post("/api/drives/photos/move", json={"pool": "1"}).status_code == 409
    assert c.post("/api/drives/plex/move", json={"pool": "1"}).status_code == 200


def test_removing(pools):
    app, helper, c, tmp = pools
    make(c)
    c.post("/api/drives", json={"name": "Work", "pool": "1"})
    put(c, "work", "a.txt")
    assert c.delete("/api/drives/plex").status_code == 400
    assert c.delete("/api/drives/work").status_code == 409
    assert c.delete("/api/pools/1", params={"confirm": "ERASE"}).status_code == 409
    c.post("/api/files/delete", json={"drive": "work", "path": "a.txt"})
    assert c.delete("/api/drives/work").status_code == 200 and c.get("/api/trash").json()["items"] == []
    assert c.delete("/api/pools/1", params={"confirm": "ERASE"}).status_code == 200
    for main in ("main", "fast"):
        assert c.delete(f"/api/pools/{main}", params={"confirm": "ERASE"}).status_code == 404


def test_only_the_owner(pools):
    app, helper, c, _ = pools
    person(app, c, "Ada", level="admin")
    ada = client(app)
    ada.post("/api/login", json={"name": "Ada", "password": PW})
    assert make(ada).status_code == 403 and ada.post("/api/drives", json={"name": "X"}).status_code == 403
    assert ada.post("/api/drives/plex/move", json={"pool": "1"}).status_code == 403


def test_shared_drives_are_found_after_a_new_install(pools):
    app, helper, c, _ = pools
    helper.book["drives"]["old-work"] = {"pool": "1", "name": "Old work", "here": True}
    app.state.core.system._cache.clear()
    app.state.core.prepare_storage()
    assert "Old work" in [d["name"] for d in c.get("/api/drives").json()["drives"]]


def test_a_moved_drive_is_shared_again(pools):
    app, helper, c, _ = pools
    core, plans = app.state.core, []
    plain = helper.__class__.__call__

    class Shared(helper.__class__):
        def __call__(self, *args, stdin=None):
            if args[0] == "remote":
                return {"drives": {"state": "on"}, "away": {"state": "off"}}
            if args[0] == "shares":
                plans.append([s["key"] for s in json.loads(stdin)["shares"]])
                return {"ok": True}
            return plain(self, *args, stdin=stdin)
    helper.__class__ = Shared
    make(c)
    core.keep_shares()
    assert "photos" in plans[-1]
    c.post("/api/drives/photos/move", json={"pool": "1"})
    assert "photos" not in plans[-1]
    helper.book["move"] = {"state": "idle"}
    helper.book["drives"]["photos"] = {"pool": "1", "name": "Photos", "here": True}
    core.system._cache.clear()
    core.keep_shares()
    assert "photos" in plans[-1]
    n = len(plans)
    core.keep_shares()
    assert len(plans) == n
