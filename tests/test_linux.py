"""Checks for the real-server part, with a stand-in for the helper program.
The helper itself is tested on a real Linux install in a virtual machine."""
import importlib.machinery
import importlib.util
import io
import json
import time
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kuraboshi.api import create_app
from kuraboshi.system import LinuxSystem, SystemTrouble

PW = "correct horse battery"


class FakeHelper:
    def __init__(self, mount):
        self.mount, self.calls = mount, []
        self.state, self.health = "none", None
        self.temps = [40, 41, 42, 43]

    def __call__(self, *args):
        self.calls.append(args)
        if args[0] == "disks":
            return [{"id": f"wwn-{i}", "path": f"/dev/sd{'abcd'[i]}", "model": "ST1200", "serial": f"S{i}", "size": 1200 * 10**9,
                     "holds": [], "in_use": False, "problem": None, "temp": t, "health": "Good", "bad_sectors": 0,
                     "hours": 100, "max_temp": 60} for i, t in enumerate(self.temps)]
        if args[0] == "pool":
            return {"state": self.state, "health": self.health, "members": [], "note": ""}
        if args[0] in ("create", "use"):
            self.state, self.health = "ready", "ONLINE"
            self.mount.mkdir(exist_ok=True)
        return {"ok": True}


@pytest.fixture
def rig(tmp_path):
    helper = FakeHelper(tmp_path / "pool")
    system = LinuxSystem(helper, tmp_path / "pool")
    system.CACHE = -1
    system.ready = lambda: helper.state == "ready"
    app = create_app(tmp_path / "data", system, watch_heat=False)
    app.state.core.setup_code = "ABCD-EFGH"
    return app, helper, TestClient(app, headers={"X-Kuraboshi": "1"}), tmp_path


def own(c, code="abcd efgh"):
    return c.post("/api/setup", json={"name": "Olive", "password": PW, "code": code})


def test_setup_needs_the_code_on_the_screen(rig):
    app, _, c, _ = rig
    assert c.get("/api/state").json()["needs_code"]
    assert own(c, "").status_code == 401
    assert own(c, "WRNG-CODE").status_code == 401
    assert own(c).status_code == 200
    assert not c.get("/api/state").json()["needs_code"]


def test_setup_code_cannot_be_guessed_forever(rig):
    _, _, c, _ = rig
    for _ in range(5):
        assert own(c, "AAAA-AAAA").status_code == 401
    assert own(c).status_code == 429


def test_nothing_is_written_before_the_storage_exists(rig):
    app, _, c, tmp = rig
    own(c)
    assert c.get("/api/state").json()["storage"] is None
    assert c.get("/api/drives").json()["drives"] == []
    r = c.put("/api/files/upload", params={"drive": "plex", "path": "a.txt"}, content=b"x")
    assert r.status_code == 503
    assert not (tmp / "pool").exists() and not (tmp / "data" / "drives").exists()


def test_making_the_storage(rig):
    app, helper, c, tmp = rig
    own(c)
    ids = [f"wwn-{i}" for i in range(4)]
    make = lambda **k: c.post("/api/storage/create", json={"layout": "raidz1", "disks": ids, "confirm": "ERASE", **k})
    assert make(confirm="erase").status_code == 400
    assert make(disks=["wwn-9"]).status_code == 400
    assert make(layout="raid0").status_code == 400
    assert not any(a[0] == "create" for a in helper.calls)
    assert make().status_code == 200
    assert ("create", "raidz1", *ids) in helper.calls
    assert make().status_code == 409                       # never twice
    assert c.put("/api/files/upload", params={"drive": "plex", "path": "a.txt"}, content=b"x").status_code == 200
    assert (tmp / "pool" / "drives" / "plex" / "a.txt").read_bytes() == b"x"
    assert (tmp / "data" / "kuraboshi.db").exists()        # accounts stay on the system drive


def test_trash_is_not_forgotten_while_the_storage_is_away(rig):
    app, helper, c, tmp = rig
    own(c)
    helper("create")
    app.state.core.prepare_storage()
    c.put("/api/files/upload", params={"drive": "plex", "path": "a.txt"}, content=b"x")
    c.post("/api/files/delete", json={"drive": "plex", "path": "a.txt"})
    app.state.core.x("update trash set at=1")              # long past its time
    helper.state = "none"
    app.state.core.purge()
    assert c.post("/api/trash/empty").status_code == 503
    assert len(app.state.core.q("select * from trash")) == 1
    helper.state = "ready"
    app.state.core.purge()
    assert len(app.state.core.q("select * from trash")) == 0


def test_only_the_owner_reaches_storage(rig):
    app, helper, c, _ = rig
    own(c)
    r = c.post("/api/users", json={"name": "Ada", "level": "admin"}).json()
    ada = TestClient(app, headers={"X-Kuraboshi": "1"})
    ada.post("/api/claim", json={"name": "Ada", "code": r["code"], "password": PW})
    assert ada.get("/api/storage").status_code == 403
    assert ada.post("/api/storage/create", json={"layout": "raidz1", "disks": ["wwn-0"], "confirm": "ERASE"}).status_code == 403
    assert ada.post("/api/power", json={"action": "restart"}).status_code == 200   # admins may, by default


def test_heat_needs_two_hot_readings(rig):
    app, helper, c, _ = rig
    core = app.state.core
    assert core.check_heat() == "ok"
    helper.temps[2] = 58
    assert core.check_heat() == "ok" and ("poweroff",) not in helper.calls
    helper.temps[2] = 42
    core.check_heat()                                      # one odd reading: forgotten
    helper.temps[2] = 58
    core.check_heat()
    assert ("poweroff",) not in helper.calls
    assert core.check_heat() == "hot" and ("poweroff",) in helper.calls


def test_quiet_drives_are_reported_not_ignored(rig):
    app, helper, c, _ = rig
    own(c)
    core = app.state.core
    helper.temps[1] = None
    assert core.check_heat() == "ok"
    helper.temps[3] = 58                                   # the others are still watched
    core.check_heat()
    assert core.check_heat() == "hot"
    helper.temps[:] = [None] * 4
    assert core.check_heat() == "unknown"
    h = c.get("/api/health").json()
    assert h["disks"][0]["state"] == "unknown"
    assert any("isn't reporting" in e["text"] for e in h["events"])


def test_a_failed_drive_is_noted(rig):
    app, helper, c, _ = rig
    own(c)
    helper("create")
    app.state.core.check_pool()
    helper.health = "DEGRADED"
    app.state.core.check_pool()
    app.state.core.check_pool()
    events = c.get("/api/health").json()["events"]
    assert len(events) == 1 and "degraded" in events[0]["text"]


def test_helper_trouble_reaches_the_page(rig):
    app, helper, c, _ = rig
    own(c)
    def broken(*a):
        raise SystemTrouble("The drive cables came loose.")
    app.state.core.system._helper = broken
    r = c.get("/api/storage")
    assert r.status_code == 502 and "cables" in r.json()["detail"]


# ---- the helper's reading of what drives answer ----
@pytest.fixture
def helper_module():
    path = Path(__file__).parent.parent / "installer" / "kuraboshi-helper"
    loader = importlib.machinery.SourceFileLoader("khelper", str(path))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("khelper", loader))
    loader.exec_module(mod)
    return mod


def test_an_updater_that_says_nothing_is_a_problem(helper_module, monkeypatch):
    monkeypatch.setattr(helper_module.os, "geteuid", lambda: 0)
    monkeypatch.setattr(helper_module.sys, "stdin", io.StringIO("github_pat_x"))
    for said, good in (('{"key": true}', True), ("", False), ('{"error": "No."}', False)):
        helper_module.run = lambda *a, ok=False, stdin=None: said
        if good:
            assert helper_module.main(["update-key"])["key"]
        else:
            with pytest.raises(helper_module.Trouble):
                helper_module.main(["update-key"])


def answer(mod, data):
    mod.run = lambda *cmd, ok=False: data if isinstance(data, str) else json.dumps(data)
    return mod.smart("/dev/sda")


def test_reading_a_sas_drive(helper_module):
    out = answer(helper_module, {"device": {"protocol": "SCSI"}, "smart_status": {"passed": True},
                                 "temperature": {"current": 38, "drive_trip": 60}, "power_on_time": {"hours": 41230},
                                 "scsi_grown_defect_list": 0})
    assert (out["temp"], out["health"], out["max_temp"], out["hours"], out["bad_sectors"]) == (38, "Good", 60, 41230, 0)
    out = answer(helper_module, {"smart_status": {"passed": True}, "temperature": {"current": 38}, "scsi_grown_defect_list": 12})
    assert out["health"] == "Good, 12 bad sectors"
    assert answer(helper_module, {"smart_status": {"passed": False}})["health"] == "Failing"


def test_reading_odd_answers(helper_module):
    for data in ("", "not json", {}, {"temperature": {"current": 0}}, {"temperature": {"current": 255}}):
        assert answer(helper_module, data)["temp"] is None


def test_helper_refuses_everything_else(helper_module, monkeypatch):
    monkeypatch.setattr(helper_module.os, "geteuid", lambda: 0)
    for args in ([], ["rm"], ["create"], ["create", "raidz1", "a;b", "c"], ["create", "raid0", "a"], ["poweroff", "now"], ["disks", "x"]):
        with pytest.raises(helper_module.Trouble):
            helper_module.main(args)


def test_updates_page(rig):
    app, helper, c, _ = rig
    own(c)
    info = {"installed": "0.4.1", "new": {"version": "0.4.2", "notes": ""}, "previous": None, "auto": True, "busy": None}
    normal = app.state.core.system._helper
    app.state.core.system._helper = lambda *a: helper.calls.append(a) or (info if a == ("updates",) else {"ok": True} if a[0].startswith("update") else normal(*a))
    assert c.get("/api/updates").json()["installed"] == "0.4.1"
    assert c.post("/api/updates", json={"action": "now"}).status_code == 200 and ("update-now",) in helper.calls
    assert c.post("/api/updates", json={"action": "auto-off"}).status_code == 200 and ("update-auto", "off") in helper.calls
    assert c.post("/api/updates", json={"action": "rm"}).status_code == 400
    info["busy"] = "0.4.2"
    assert c.post("/api/updates", json={"action": "now"}).status_code == 409
    r = c.post("/api/users", json={"name": "Ada", "level": "admin"}).json()
    ada = TestClient(app, headers={"X-Kuraboshi": "1"})
    ada.post("/api/claim", json={"name": "Ada", "code": r["code"], "password": PW})
    assert ada.get("/api/updates").status_code == 403 and ada.post("/api/updates", json={"action": "now"}).status_code == 403
    assert ada.post("/api/updates/key", json={"text": "github_pat_x"}).status_code == 403 and ada.post("/api/updates", json={"action": "key-off"}).status_code == 403


def test_update_key(rig):
    app, helper, c, _ = rig
    own(c)
    core, given = app.state.core, []
    info = {"installed": "0.4.1", "new": None, "busy": None, "key": False, "key_until": None}
    normal = core.system._helper
    core.system._helper = lambda *a, stdin=None: given.append((a, stdin)) or (info if a == ("updates",) else {"ok": True} if a[0].startswith("update") else normal(*a, stdin=stdin))
    assert c.post("/api/updates/key", json={"text": " github_pat_abc \n"}).status_code == 200
    assert (("update-key",), "github_pat_abc") in given                 # never where the list of running programs shows it
    assert "github_pat" not in json.dumps([dict(r) for r in core.q("select * from events")])
    told = lambda: [r["text"] for r in core.q("select text from alerts")]
    core.watch_updates()                                                # no key, or one that never runs out
    asked = lambda: [a for a, _ in given if a == ("update-apps",)]
    assert len(asked()) == 1                                            # no apps yet, so they are fetched
    info["apps"] = {"windows": "1.0.4"}
    for until, left, many in (("2027-12-31", 60, 0), ("2027-12-31", 14, 1), ("2027-12-31", 13, 1), ("2027-12-31", 3, 2), ("2027-12-31", 1, 2),
                              ("2027-12-31", 0, 3), ("2027-12-31", -1, 3), ("2028-12-30", 364, 3)):
        info["key_until"] = until
        core.today = lambda: date.fromisoformat(until) - timedelta(days=left)
        core.watch_updates()
        assert len(told()) == many, (until, left, told())
    assert "Updates page" in told()[0] and len(asked()) == 1
    info["key_error"] = "The update key may not read it."
    for _ in range(3):
        core.watch_updates()
    assert told()[3:] == ["The update key may not read it."]            # once
    info.update(key_error=None, checked=time.time() - 86400)
    core.watch_updates()
    info["checked"] = time.time() - 5 * 86400
    for _ in range(3):
        core.watch_updates()
    assert len(told()) == 5 and "couldn't look for new versions" in told()[4]


def test_apps_come_from_the_server(rig, tmp_path):
    app, _, c, _ = rig
    own(c)
    apps = app.state.core.system.apps = tmp_path / "apps"
    assert c.get("/api/apps/windows.json").status_code == 404 and "Look for a new version" in c.get("/api/apps/windows.json").json()["detail"]
    apps.mkdir()
    (apps / "windows.json").write_text('{"version": "1.0.4"}')
    (apps / "Kuraboshi-Android.apk").write_bytes(b"app")
    (tmp_path / "secret.json").write_text("no")
    assert c.get("/api/apps/windows.json").json()["version"] == "1.0.4"
    assert c.get("/api/devices").json()["apps"] == ["Kuraboshi-Android.apk"] and c.get("/api/phone").json()["android_here"] is True
    r = c.get("/api/apps/Kuraboshi-Android.apk")
    assert r.content == b"app" and r.headers["content-type"] == "application/vnd.android.package-archive" and "attachment" in r.headers["content-disposition"]
    for name in ("..%2Fsecret.json", "%2e%2e%2fsecret.json", "windows.json.new", ".hidden.json"):
        assert c.get("/api/apps/" + name).status_code == 404
    stranger = TestClient(app)
    assert stranger.get("/api/apps/windows.json").status_code == 401
    key = c.post("/api/devices/pair", json={"name": "Olive", "password": PW, "device": "PC"}).json()["token"]
    assert stranger.get("/api/apps/windows.json", headers={"Authorization": "Bearer " + key}).status_code == 200
    assert stranger.get("/api/apps/windows.json", headers={"Authorization": "Bearer no"}).status_code == 401
