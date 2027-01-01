"""Checks for virtual machines, without starting any.
Real ones are started in ci/vm-test.py."""
import json
import os
import shutil
import subprocess
import sys

import pytest
from starlette.websockets import WebSocketDisconnect

from test_devices import client, person
from test_linux import PW
from test_minecraft import rig  # noqa: F401  the same stand-in server

pytestmark = pytest.mark.skipif(sys.platform == "win32" or not shutil.which("qemu-img"), reason="needs Linux and qemu-img")


@pytest.fixture
def vms(rig, monkeypatch):  # noqa: F811
    app, helper, c, tmp = rig
    helper.machines = {}
    plain = helper.__class__.__call__

    def call(self, *args, stdin=None):
        if args[0] == "machines":
            return self.machines
        if args[0] == "machine-start":
            self.machines[args[1]] = {"state": "active"}
        if args[0] in ("machine-off", "machine-kill", "machine-forget"):
            self.machines.pop(args[1], None)
        return plain(self, *args, stdin=stdin)
    monkeypatch.setattr(helper.__class__, "__call__", call)
    app.state.machines.host_cpus = 8
    monkeypatch.setattr("kuraboshi.machines.FIRMWARE", tmp)
    for name in ("OVMF_VARS_4M.fd", "OVMF_VARS_4M.ms.fd"):
        (tmp / name).write_text(name)
    (tmp / "pool/drives/nokaze/my-os.iso").write_bytes(b"build 1")
    return app, helper, c, tmp


def make(c, **more):
    return c.post("/api/machines", json={"name": "Test PC", "iso_drive": "nokaze", "iso_path": "my-os.iso", "size": 10, **more})


def test_make_and_turn_on(vms):
    app, helper, c, tmp = vms
    assert [i["path"] for i in c.get("/api/machines/images").json()["images"]] == ["my-os.iso"]
    m = make(c).json()
    assert m["state"] == "off"
    box = tmp / "pool/machines/1/box"
    assert (box / "firmware.fd").read_text() == "OVMF_VARS_4M.fd" and (box / "disk.qcow2").exists()
    assert c.post("/api/machines/1/power", json={"action": "on"}).json()["state"] == "on"
    assert (box / "start.iso").read_bytes() == b"build 1" and json.loads((tmp / "pool/machines/1/setup.json").read_text())["iso_first"] is False
    # nothing about it can be changed while it is on
    for r in (c.put("/api/machines/1", json={"name": "x"}), c.post("/api/machines/1/empty"), c.post("/api/machines/1/points", json={"text": ""})):
        assert r.status_code == 409
    c.post("/api/machines/1/power", json={"action": "cut"})
    new = tmp / "new"
    new.write_bytes(b"build 2")
    os.replace(new, tmp / "pool/drives/nokaze/my-os.iso")
    c.post("/api/machines/1/power", json={"action": "on"})
    assert (box / "start.iso").read_bytes() == b"build 2"


def test_what_it_starts_from(vms, monkeypatch):
    """Its own disk, unless asked for the image, or an old PC has nothing on its disk yet."""
    app, helper, c, tmp = vms
    said = []
    monkeypatch.setattr(app.state.machines, "control", lambda mid, name, **a: said.append(a.get("value", name)))
    first = lambda: json.loads((tmp / "pool/machines/1/setup.json").read_text())["iso_first"]
    power = lambda action: c.post("/api/machines/1/power", json={"action": action})
    make(c)
    power("on")
    assert first() is False and said == []
    power("cut"), power("image")
    assert first() is True and said == [3]
    power("cut"), c.put("/api/machines/1", json={"name": "Old", "start": "bios", "iso_drive": "nokaze", "iso_path": "my-os.iso"})
    said.clear(), power("on")
    assert first() is True and said == [3]
    power("reset")
    assert said == [3, 0, "system_reset"]
    power("cut")
    disk, raw = tmp / "pool/machines/1/box/disk.qcow2", tmp / "raw"
    raw.write_bytes(bytes(510) + b"\x55\xaa" + bytes(1 << 20))
    subprocess.run(["qemu-img", "convert", "-O", "qcow2", raw, disk], check=True)
    said.clear(), power("on"), power("reset")
    assert first() is False and said == [3, "system_reset"] and not list(disk.parent.glob("first-*"))
    power("cut"), c.put("/api/machines/1", json={"name": "No disc"})
    assert power("image").status_code == 400


def test_only_images_you_can_open(vms):
    app, helper, c, tmp = vms
    os.symlink("/etc/passwd", tmp / "pool/drives/nokaze/evil.iso")
    (tmp / "pool/drives/nokaze/notes.txt").write_text("x")
    for path in ("evil.iso", "notes.txt", "../photos/x.iso", "gone.iso"):
        assert make(c, iso_path=path).status_code in (400, 403, 404)
    person(app, c, "Sam", access={"plex": 1})
    sam = client(app)
    sam.post("/api/login", json={"name": "Sam", "password": PW})
    assert sam.get("/api/machines").status_code == 403
    c.put("/api/levels", json={"perm": "machines", "level": "member", "on": True})
    assert sam.get("/api/machines/images").json()["images"] == [] and make(sam).status_code == 403


def test_checkpoints(vms):
    app, helper, c, tmp = vms
    make(c, start="secure")
    box = tmp / "pool/machines/1/box"
    assert (box / "firmware.fd").read_text() == "OVMF_VARS_4M.ms.fd"
    pid = c.post("/api/machines/1/points", json={"text": "Fresh"}).json()["points"][0]["id"]
    (box / "firmware.fd").write_text("changed")
    assert c.post(f"/api/machines/1/points/{pid}").status_code == 200 and (box / "firmware.fd").read_text() == "OVMF_VARS_4M.ms.fd"
    assert c.delete(f"/api/machines/1/points/{pid}").json()["points"] == []
    c.post("/api/machines/1/points", json={"text": "Again"})
    assert c.post("/api/machines/1/empty").json()["points"] == []
    assert c.put("/api/machines/1", json={"name": "Old PC", "start": "bios"}).json()["start"] == "bios" and not (box / "firmware.fd").exists()


def test_memory_is_shared_with_minecraft(vms):
    app, helper, c, _ = vms
    assert c.get("/api/machines").json()["left"] == 27
    c.post("/api/h/servers", json={"name": "Friday", "game": "Minecraft", "size": 16, "flavor": "Plain", "version": "26.4", "eula": True})
    make(c, memory=8), make(c, memory=8)
    assert c.post("/api/machines/1/power", json={"action": "on"}).status_code == 200
    assert c.get("/api/h/games").json()["left"] == 3
    assert c.post("/api/machines/2/power", json={"action": "on"}).status_code == 409


def test_the_screen_is_only_for_our_own_page(vms):
    app, helper, c, _ = vms
    make(c)
    for headers in ({}, {"origin": "https://evil.example"}):
        with pytest.raises(WebSocketDisconnect):
            with c.websocket_connect("/api/machines/1/screen", headers=headers):
                pass
    with pytest.raises(WebSocketDisconnect):
        with client(app).websocket_connect("/api/machines/1/screen", headers={"origin": "http://testserver"}):
            pass
