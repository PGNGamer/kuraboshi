"""Checks for the fast space and the M.2 heat limit. Moving, copying and losing a
real drive is tried in a virtual PC (ci/vm-test.py)."""
import os
import shutil
import time

import pytest

from test_devices import client, person
from test_linux import PW
from test_machines import vms  # noqa: F401
from test_minecraft import make, rig  # noqa: F401


@pytest.fixture
def fast(rig):  # noqa: F811
    app, helper, c, tmp = rig
    helper.fast = {"state": "off"}
    helper.extra = {"id": "nvme-big", "path": "/dev/nvme0n1", "model": "SN850X", "serial": "M2", "size": 4000 * 10**9, "holds": [], "in_use": False, "pool": None,
                    "m2": True, "problem": None, "temp": 60, "warm_temp": 84, "health": "Good", "bad_sectors": None, "hours": 1, "max_temp": None}
    plain = helper.__class__.__call__

    class Fast(helper.__class__):
        def __call__(self, *args, stdin=None):
            if args[0] == "fast":
                return self.fast
            if args[0] == "disks":
                return plain(self, *args) + [dict(self.extra)]
            return plain(self, *args, stdin=stdin)
    helper.__class__ = Fast
    return app, helper, c, tmp


def ask(c, action, **more):
    return c.post("/api/storage/fast", json={"action": action, **more})


def test_an_m2_drive_has_its_own_heat_limit(fast):
    app, helper, c, _ = fast
    core = app.state.core
    assert core.check_heat() == "ok"                     # 60° would shut down for a hard drive
    disks = c.get("/api/health").json()["disks"]
    assert [d["limit"] for d in disks] == [55] * 4 + [84] and disks[4]["state"] == "ok"
    helper.extra["temp"] = 80
    assert core.check_heat() == "warm"
    helper.extra["temp"], helper.extra["warm_temp"] = 81, None      # one that doesn't say gets 80
    core.check_heat()
    assert core.check_heat() == "hot" and ("poweroff",) in helper.calls


def test_a_hard_drive_near_its_limit_counts_more_than_a_warm_m2(fast):
    app, helper, c, _ = fast
    helper.temps = [40, 41, 42, 52]
    assert app.state.core.check_heat() == "warm"
    helper.temps = [40, 41, 42, 56]
    app.state.core.check_heat()
    assert app.state.core.check_heat() == "hot"


def test_making_fast_space(fast):
    app, helper, c, _ = fast
    assert ask(c, "on", disk="nvme-big").status_code == 400                      # not confirmed
    assert ask(c, "on", disk="wwn-9", confirm="ERASE").status_code == 400
    assert ask(c, "off").status_code == 409
    assert ask(c, "on", disk="nvme-big", confirm="ERASE").status_code == 200 and ("fast-on", "nvme-big") in helper.calls
    person(app, c, "Ada", level="admin")
    ada = client(app)
    ada.post("/api/login", json={"name": "Ada", "password": PW})
    assert ask(ada, "copy").status_code == 403


@pytest.mark.parametrize("state", ["working", "interrupted", "missing"])
def test_nothing_is_written_while_the_drive_is_away(fast, state):
    app, helper, c, tmp = fast
    make(c)
    helper.games.clear()
    helper.fast = {"state": state, "doing": "on"}
    host = app.state.hosting
    host.runner.at = 0
    before = len([x for x in helper.calls if x[0] == "game-start"])
    host.keep_running()
    host.run_due_backups()
    assert len([x for x in helper.calls if x[0] == "game-start"]) == before
    assert make(c).status_code == 503 and c.post("/api/h/servers/1/power", json={"action": "start"}).status_code == 503
    assert c.get("/api/h/servers").status_code == 200
    assert ask(c, {"working": "off", "interrupted": "again", "missing": "recover"}[state]).status_code == (409 if state == "working" else 200)


def test_the_nightly_copy(fast, monkeypatch):
    app, helper, _, _ = fast
    core = app.state.core
    copies = lambda: helper.calls.count(("fast-copy",))
    core.keep_fast()
    assert copies() == 0                                  # not on
    helper.fast = {"state": "on"}
    core.keep_fast()
    assert copies() == 1                                  # the first one right away
    helper.fast = {"state": "on", "copy_tried": time.time() - 60}
    core.keep_fast()
    assert copies() == 1                                  # not again and again when it fails
    day = time.mktime((2026, 12, 31, 2, 0, 0, 0, 0, -1))
    helper.fast = {"state": "on", "copied_at": day - 23 * 3600, "copy_tried": day - 23 * 3600}
    for hour, wanted in ((2, 1), (3, 2)):
        monkeypatch.setattr("kuraboshi.core.time.time", lambda: day + (hour - 2) * 3600)
        core.keep_fast()
        assert copies() == wanted


@pytest.mark.skipif(not shutil.which("qemu-img"), reason="needs qemu-img")
def test_an_image_is_copied_once_when_machines_are_on_another_drive(vms, monkeypatch):  # noqa: F811
    app, helper, c, tmp = vms
    monkeypatch.setattr("kuraboshi.machines.os.link", lambda *a, **k: (_ for _ in ()).throw(OSError(18, "another drive")))
    c.post("/api/machines", json={"name": "Test PC", "iso_drive": "nokaze", "iso_path": "my-os.iso", "size": 10})
    iso = tmp / "pool/machines/1/box/start.iso"

    def on():
        c.post("/api/machines/1/power", json={"action": "on"}).raise_for_status()
        c.post("/api/machines/1/power", json={"action": "cut"})
        return iso.stat().st_ino
    first = on()
    assert iso.read_bytes() == b"build 1" and on() == first
    (tmp / "pool/drives/nokaze/my-os.iso").write_bytes(b"build 22")
    assert on() != first and iso.read_bytes() == b"build 22"


def test_a_mod_can_come_from_another_drive(fast, monkeypatch):
    app, helper, c, tmp = fast
    make(c, flavor="Fabric")
    real = os.replace

    def replace(a, b):
        if "incoming" in str(a):
            raise OSError(18, "another drive")
        return real(a, b)
    monkeypatch.setattr("kuraboshi.hosting.os.replace", replace)
    assert [m["name"] for m in c.put("/api/h/servers/1/mods/upload?name=a.jar", content=b"mod").json()["mods"]] == ["a.jar"]


def test_a_drive_that_was_let_go_can_be_picked_again(fast):
    app, helper, c, _ = fast
    system = app.state.core.system
    system.CACHE = 60
    helper.fast, helper.extra = {"state": "on"}, {**helper.extra, "in_use": True, "pool": "kurafast"}
    assert c.get("/api/storage").json()["disks"][4]["in_use"]
    helper.fast, helper.extra = {"state": "off"}, {**helper.extra, "in_use": False, "pool": None}
    system._cache["fast"] = (time.monotonic() - 5, system._cache["fast"][1])
    assert ask(c, "on", disk="nvme-big", confirm="ERASE").status_code == 200
