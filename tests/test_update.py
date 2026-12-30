"""Checks for the updater, in a pretend system folder. The whole thing is also
tested on a real install in a virtual machine (ci/vm-test.py)."""
import importlib.machinery
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent


@pytest.fixture
def up(tmp_path, monkeypatch):
    loader = importlib.machinery.SourceFileLoader("kupdate", str(ROOT / "installer" / "kuraboshi-update"))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("kupdate", loader))
    loader.exec_module(mod)
    for name in ("HOME", "STATE_DIR", "DATA", "BIN", "UNITS", "INCOMING"):
        d = tmp_path / name.lower()
        d.mkdir()
        monkeypatch.setattr(mod, name, str(d))
    mod.server = {}
    mod.fetch = lambda name, limit: mod.server[name]
    mod.calls = []

    def run(*cmd, ok=False):
        mod.calls.append(cmd)
        if cmd[0] == "cp":
            subprocess.run(cmd, check=True)
        return ""
    mod.run = run
    mod.answers = lambda: True
    mod.PAUSE = 0
    release(mod, tmp_path, "0.4.1")
    mod.unpack(json.loads(mod.server["update.json"]))
    mod.point("current", "0.4.1")
    mod.apply("0.4.1")
    (tmp_path / "data" / "kuraboshi.db").write_text("accounts")
    return mod


def release(mod, tmp, version):
    out = tmp / f"rel-{version}"
    subprocess.run([ROOT / "installer" / "package.sh", version, out], check=True)
    for f in out.iterdir():
        mod.server[f.name] = f.read_bytes()


def test_installs_a_newer_version_once(up, tmp_path):
    release(up, tmp_path, "0.4.10")
    up.install()
    s = up.status()
    assert (s["installed"], s["previous"], s["new"], s["result"]) == ("0.4.10", "0.4.1", None, "Updated to 0.4.10.")
    assert (tmp_path / "home" / "current" / "kuraboshi" / "version.txt").read_text().strip() == "0.4.10"
    up.install()
    assert up.status()["result"] == "Already on the newest version."
    release(up, tmp_path, "0.4.9")                       # older than 0.4.10, although "9" sorts after "10"
    up.install()
    assert up.status()["installed"] == "0.4.10"


def test_only_two_versions_are_kept(up, tmp_path):
    for v in ("0.4.2", "0.4.3", "0.5.1"):
        release(up, tmp_path, v)
        up.install()
    assert sorted(p.name for p in (tmp_path / "home" / "versions").iterdir()) == ["0.4.3", "0.5.1"]


def test_a_broken_version_is_undone_and_skipped(up, tmp_path):
    release(up, tmp_path, "0.4.2")
    db = tmp_path / "data" / "kuraboshi.db"

    def fail():
        db.write_text("changed by the broken version")
        return False
    up.answers = fail
    up.install()
    s = up.status()
    assert s["installed"] == "0.4.1" and s["new"] is None and "didn't start" in s["result"]
    assert db.read_text() == "accounts"
    up.answers = lambda: True
    up.install()
    assert up.status()["installed"] == "0.4.1"           # not tried again
    release(up, tmp_path, "0.4.3")
    up.install()
    assert up.status()["installed"] == "0.4.3"           # but the next one is


def test_going_back(up, tmp_path):
    release(up, tmp_path, "0.4.2")
    up.install()
    up.back()
    assert up.status()["installed"] == "0.4.1"
    up.nightly()
    assert up.status()["installed"] == "0.4.1"           # the night doesn't undo it


def test_damaged_or_strange_downloads_are_refused(up, tmp_path):
    release(up, tmp_path, "0.4.2")
    up.server["kuraboshi-0.4.2.tar.gz"] += b"x"
    with pytest.raises(up.Trouble, match="damaged"):
        up.install()
    good = json.loads(up.server["update.json"])
    for change in ({"file": "../../etc/passwd"}, {"version": "0.4.2/../x"}, {"sha256": "no"}, {"version": None}):
        up.server["update.json"] = json.dumps({**good, **change}).encode()
        with pytest.raises(up.Trouble):
            up.newest()
    up.server["update.json"] = b"<html>"
    with pytest.raises(up.Trouble):
        up.newest()
    s = up.status()
    assert s["installed"] == "0.4.1" and s["busy"] is None


def test_night_waits_for_uploads_and_the_switch(up, tmp_path):
    release(up, tmp_path, "0.4.2")
    part = tmp_path / "incoming" / "abc"
    part.write_text("half a film")
    up.nightly()
    assert up.status()["installed"] == "0.4.1"
    part.unlink()
    up.main(["auto", "off"])
    up.nightly()
    s = up.status()
    assert s["installed"] == "0.4.1" and s["new"]["version"] == "0.4.2"
    up.main(["auto", "on"])
    up.nightly()
    assert up.status()["installed"] == "0.4.2"


def test_version_03_can_start_using_updates(up, tmp_path):
    home = tmp_path / "home"
    subprocess.run(["rm", "-rf", home / "versions", home / "current"], check=True)
    old = home / "kuraboshi"
    old.mkdir()
    (old / "__init__.py").write_text('__version__ = "0.3.0"\n')
    release(up, tmp_path, "0.4.2")
    up.install()
    s = up.status()
    assert (s["installed"], s["previous"]) == ("0.4.2", "0.3.0")
