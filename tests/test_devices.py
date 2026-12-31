"""Checks for paired computers, network drives and access from outside."""
import json
import time

import pytest
from fastapi.testclient import TestClient

from kuraboshi.api import create_app
from kuraboshi.core import is_away
from kuraboshi.system import LinuxSystem
from test_linux import PW, FakeHelper, own


class Helper(FakeHelper):
    def __init__(self, mount):
        super().__init__(mount)
        self.net, self.plans = "on", []

    def __call__(self, *args, stdin=None):
        if args[0] == "remote":
            return {"drives": {"state": self.net}, "away": {"state": "on", "ip": "100.70.1.2", "name": "kuraboshi.tail1.ts.net"}}
        if args[0] == "shares":
            self.plans.append(json.loads(stdin))
            return {"ok": True}
        return super().__call__(*args)


@pytest.fixture
def rig(tmp_path):
    helper = Helper(tmp_path / "pool")
    system = LinuxSystem(helper, tmp_path / "pool")
    system.CACHE = -1
    system.ready = lambda: helper.state == "ready"
    app = create_app(tmp_path / "data", system, watch_heat=False)
    app.state.core.setup_code = "ABCD-EFGH"
    c = TestClient(app, headers={"X-Kuraboshi": "1"})
    own(c)
    helper("create")
    app.state.core.prepare_storage()
    return app, helper, c, tmp_path


def client(app, address="192.168.1.5"):
    async def at(scope, receive, send):       # the server's own version of these libraries has no other way to say it
        if scope["type"] in ("http", "websocket"):
            scope["client"] = (address, 5000)
        await app(scope, receive, send)
    return TestClient(at, headers={"X-Kuraboshi": "1"})


def person(app, owner, name, level="member", access=None, away=True):
    r = owner.post("/api/users", json={"name": name, "level": level, "access": access or {}, "away": away}).json()
    client(app).post("/api/claim", json={"name": name, "code": r["code"], "password": PW})
    return r["id"]


def pair(app, name, device="PC", address="192.168.1.5"):
    r = client(app, address).post("/api/devices/pair", json={"name": name, "password": PW, "device": device})
    if r.status_code != 200:
        return r
    c = client(app, address)
    c.headers["Authorization"] = "Bearer " + r.json()["token"]
    return c


def test_pairing_gives_the_computer_its_own_key(rig):
    app, helper, owner, _ = rig
    assert client(app).post("/api/devices/pair", json={"name": "Olive", "password": "wrong password", "device": "PC"}).status_code == 401
    pc = pair(app, "Olive", "Gaming PC")
    me = pc.get("/api/devices/me").json()
    assert me["user"] == "Olive" and len(me["drives"]) == 4 and me["network_drives"] and me["away_ip"] == "100.70.1.2"
    assert client(app).get("/api/devices/me").status_code == 401
    # the key opens the page without the password
    assert pc.get("/api/drives").status_code == 401
    assert pc.post("/api/devices/session").status_code == 200 and pc.get("/api/drives").status_code == 200
    assert [d["name"] for d in owner.get("/api/devices").json()["devices"]] == ["Gaming PC"]


def test_network_drive_rights_follow_the_user(rig):
    app, helper, owner, _ = rig
    uid = person(app, owner, "Sam", access={"plex": 1, "nokaze": 2}, away=False)
    pc = pair(app, "Sam")
    given = pc.post("/api/devices/drives").json()
    plan = helper.plans[-1]
    assert plan["passwords"] == {given["user"]: given["password"]} and len(given["password"]) == 32
    assert plan["home_only"] == [given["user"]]
    rights = {s["key"]: (s["view"], s["edit"]) for s in plan["shares"]}
    assert rights == {"plex": ([given["user"]], []), "photos": ([], []), "games": ([], []), "nokaze": ([], [given["user"]])}
    owner.put(f"/api/users/{uid}", json={"level": "guest", "access": {"plex": 1, "nokaze": 2}})
    assert helper.plans[-1]["users"] == []                       # guests may not add devices, by default
    assert pc.get("/api/devices/me").status_code == 401
    owner.put("/api/levels", json={"perm": "devices", "level": "guest", "on": True})
    assert {s["key"]: len(s["view"]) for s in helper.plans[-1]["shares"]}["nokaze"] == 1   # and only ever view
    owner.delete(f"/api/users/{uid}")
    assert helper.plans[-1]["users"] == [] and pc.get("/api/devices/me").status_code == 401


def test_removing_a_device_stops_it(rig):
    app, helper, owner, _ = rig
    person(app, owner, "Sam", access={"plex": 2})
    person(app, owner, "Bo", access={"plex": 2})
    sam, bo = pair(app, "Sam"), pair(app, "Bo")
    sam.post("/api/devices/drives")
    bo.post("/api/devices/session")
    did = [d for d in owner.get("/api/devices").json()["devices"] if d["owner"] == "Sam"][0]["id"]
    assert [d["owner"] for d in bo.get("/api/devices").json()["devices"]] == ["Bo"]
    assert bo.delete(f"/api/devices/{did}").status_code == 404
    assert owner.delete(f"/api/devices/{did}").status_code == 200
    assert helper.plans[-1]["users"] == [] and sam.get("/api/devices/me").status_code == 401


def test_removing_a_device_signs_its_page_out(rig):
    app, helper, owner, _ = rig
    person(app, owner, "Sam", access={"plex": 2})
    pc, browser = pair(app, "Sam"), client(app)
    pc.post("/api/devices/session")
    browser.post("/api/login", json={"name": "Sam", "password": PW})
    assert pc.get("/api/drives").status_code == 200
    owner.delete("/api/devices/1")
    assert pc.get("/api/drives").status_code == 401 and browser.get("/api/drives").status_code == 200


def test_a_forgotten_password_reset_also_drops_the_devices(rig):
    app, helper, owner, _ = rig
    uid = person(app, owner, "Sam", access={"plex": 2})
    sam = pair(app, "Sam")
    owner.post(f"/api/users/{uid}/code")
    assert sam.get("/api/devices/me").status_code == 401


def test_home_only_people_are_kept_out_from_outside(rig):
    app, helper, owner, _ = rig
    person(app, owner, "Sam", access={"plex": 2}, away=False)
    person(app, owner, "Bo", access={"plex": 2})
    assert pair(app, "Sam", address="100.99.1.1").status_code == 403
    assert pair(app, "Bo", address="100.99.1.1").get("/api/devices/me").status_code == 200
    out = client(app, "100.99.1.1")
    assert out.post("/api/login", json={"name": "Sam", "password": PW}).status_code == 403
    home = client(app)
    home.post("/api/login", json={"name": "Sam", "password": PW})
    out.cookies = home.cookies
    assert home.get("/api/drives").status_code == 200 and out.get("/api/drives").status_code == 403


def test_which_addresses_count_as_away():
    assert all(is_away(a) for a in ("100.64.0.1", "100.127.255.255", "fd7a:115c:a1e0::5", "::ffff:100.70.1.1"))
    assert not any(is_away(a) for a in ("192.168.1.2", "100.128.0.1", "10.0.0.1", "::1", "", None, "testclient"))


def test_what_windows_deletes_lands_in_the_trash_bin(rig):
    app, helper, owner, tmp = rig
    pc = pair(app, "Olive", "Gaming PC")
    pc.post("/api/devices/drives")
    bin_ = tmp / "pool" / "drives" / "nokaze" / ".kura-trash" / "kd1" / "plans"
    bin_.mkdir(parents=True)
    (bin_ / "case.blend").write_text("v1")
    (bin_ / "Copy #1 of case.blend").write_text("v2")
    assert owner.get("/api/files", params={"drive": "nokaze"}).json()["entries"] == []
    assert owner.get("/api/files", params={"drive": "nokaze", "path": ".kura-trash"}).status_code == 400
    items = owner.get("/api/trash").json()["items"]
    assert [(i["name"], i["path"], i["who"]) for i in items] == [("case.blend", "plans/case.blend", "Olive on Gaming PC")] * 2
    assert owner.post(f"/api/trash/{items[0]['id']}/restore").json()["path"] == "plans/case.blend"
    assert not (tmp / "pool" / "drives" / "nokaze" / ".kura-trash" / "kd1").exists()


def test_a_change_made_while_drives_are_off_is_caught_up(rig):
    app, helper, owner, _ = rig
    helper.net = "off"
    pc = pair(app, "Olive")
    assert not pc.get("/api/devices/me").json()["network_drives"]
    assert pc.post("/api/devices/drives").status_code == 409
    app.state.core.sync_shares()
    assert helper.plans == []
    helper.net = "on"
    app.state.core.keep_shares()
    assert len(helper.plans) == 1
    app.state.core.keep_shares()
    assert len(helper.plans) == 1                                # nothing new to say


def test_only_the_owner_opens_the_server_up(rig):
    app, helper, owner, _ = rig
    person(app, owner, "Ada", level="admin")
    ada = client(app)
    ada.post("/api/login", json={"name": "Ada", "password": PW})
    assert ada.get("/api/remote").status_code == 403 and ada.post("/api/remote", json={"action": "away-on"}).status_code == 403
    assert owner.post("/api/remote", json={"action": "away-on"}).status_code == 200 and ("remote-away-on",) in helper.calls
    assert owner.post("/api/remote", json={"action": "rm -rf"}).status_code == 400


# ---- the helper's part ----
from test_linux import helper_module  # noqa: E402,F401


def test_share_file_never_opens_a_drive_to_everybody(helper_module, tmp_path, monkeypatch):
    h = helper_module
    monkeypatch.setattr(h, "SHARE_FILE", str(tmp_path / "shares"))
    monkeypatch.setattr(h, "HOME_ONLY", str(tmp_path / "home"))
    calls = []
    h.run = lambda *cmd, ok=False: calls.append(cmd) or ("kd9:1000:\n" if cmd[0] == "pdbedit" else "")
    share = lambda key, view, edit: {"key": key, "name": "X\n[evil]", "view": view, "edit": edit}
    plan = {"users": ["kd1", "kd2"], "home_only": ["kd2"], "passwords": {}, "shares": [share("plex", ["kd1"], ["kd2"]), share("photos", [], [])]}
    h.shares(plan)
    text = (tmp_path / "shares").read_text()
    assert "[plex]" in text and "[photos]" not in text and "[evil]" not in text
    assert "valid users = kd1 kd2\n" in text and "write list = kd2\n" in text and (tmp_path / "home").read_text() == "kd2\n"
    assert ("userdel", "kd9") in calls
    calls.clear()
    h.shares({**plan, "shares": [share("plex", ["kd1", "kd2"], [])]})
    assert ("smbcontrol", "smbd", "close-share", "plex") in calls
    for bad in ({"users": ["root"]}, {"passwords": {"kd1": "short"}}, {"passwords": {"kd5": "A" * 32}}, {"shares": [share("../x", ["kd1"], [])]},
                {"shares": [share("plex", ["kd7"], [])]}, {"users": ["kd1\nkd3", "kd2"]}):
        with pytest.raises(h.Trouble):
            h.shares({**plan, **bad})


def test_the_app_can_ask_what_is_open(rig, helper_module, monkeypatch):
    app, helper, c, _ = rig
    person(app, c, "Sam", access={"nokaze": 2})
    pc = pair(app, "Sam")
    assert pc.get("/api/devices/open").json() == {"files": {}}          # no network drives yet
    helper("remote-drives-on")
    user = pc.post("/api/devices/drives").json()["user"]
    monkeypatch.setattr(app.state.core.system, "open_files", lambda who: {"nokaze": 2} if who == user else {})
    assert pc.get("/api/devices/open").json() == {"files": {"nokaze": 2}} and client(app).get("/api/devices/open").status_code == 401

    at = lambda pid: {"server_id": {"pid": pid}}
    now = {"sessions": {"1": {**at("7"), "username": "kd3"}, "2": {**at("8"), "username": "kd4"}},
           "open_files": {"/srv/kura/drives/nokaze/a": {"service_path": "/srv/kura/drives/nokaze", "opens": {"7/1": at("7"), "8/1": at("8")}},
                          "/tmp": {"service_path": "/srv/kura/drives/nokaze", "opens": {"7/2": at("7")}},           # a folder that is only looked at
                          "/srv/kura/drives/photos/b": {"service_path": "/srv/kura/drives/photos", "opens": {"8/3": at("8")}}}}
    monkeypatch.setattr(helper_module, "run", lambda *a, **k: json.dumps(now))
    assert helper_module.open_files("kd3") == {"files": {"nokaze": 1}} and helper_module.open_files("kd9") == {"files": {}}
    with pytest.raises(helper_module.Trouble):
        helper_module.open_files("root")
