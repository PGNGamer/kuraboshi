"""Checks for the updater, in a pretend system folder. The whole thing is also
tested on a real install in a virtual machine (ci/vm-test.py)."""
import importlib.machinery
import hashlib
import http.server
import importlib.util
import io
import json
import stat
import subprocess
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent


@pytest.fixture
def up(tmp_path, monkeypatch):
    loader = importlib.machinery.SourceFileLoader("kupdate", str(ROOT / "installer" / "kuraboshi-update"))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("kupdate", loader))
    loader.exec_module(mod)
    for name in ("HOME", "STATE_DIR", "DATA", "BIN", "UNITS", "INCOMING", "APPS"):
        d = tmp_path / name.lower()
        d.mkdir()
        monkeypatch.setattr(mod, name, str(d))
    monkeypatch.setattr(mod, "KEY_FILE", str(tmp_path / "etc" / "update-key"))
    monkeypatch.setattr(mod, "SOURCE_FILE", str(tmp_path / "etc" / "update-source"))
    mod.server, mod.really_reach = {}, mod.reach

    def reach(name):
        if name not in mod.server:
            raise mod.Trouble(f"no {name}")
        return io.BytesIO(mod.server[name])
    mod.reach = reach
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


# ---- a private repository ----
KEY = "github_pat_" + "a1B2" * 10


@pytest.fixture
def github(up, tmp_path, monkeypatch):
    """Stands in for GitHub's private side, and for the other place it sends people to for the files."""
    release(up, tmp_path, "0.4.2")
    files, seen = up.server, []

    class Answers(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.server.what, self.path, self.headers.get("Authorization"), self.headers.get("Accept")))
            names = sorted(files)
            if self.server.what == "files":
                return self.say(200, files[names[int(self.path[1:])]])
            if self.headers.get("Authorization") != "Bearer " + KEY:
                return self.say(401 if self.headers.get("Authorization") else 404, b"{}")
            if self.path == "/releases/latest":
                return self.say(200, json.dumps({"assets": [{"name": n, "id": i} for i, n in enumerate(names)]}).encode(),
                                {"GitHub-Authentication-Token-Expiration": "2027-12-31 08:00:00 UTC"})
            return self.say(302, b"", {"Location": f"http://127.0.0.1:{store.server_port}/{self.path.rsplit('/', 1)[1]}"})

        def say(self, status, body, more=()):
            self.send_response(status)
            for k, v in dict(more).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    both = []
    for what in ("api", "files"):
        s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answers)
        s.what = what
        threading.Thread(target=s.serve_forever, daemon=True).start()
        both.append(s)
    api, store = both
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setattr(up, "RELEASES", f"http://127.0.0.1:{api.server_port}/releases")
    monkeypatch.setattr(up, "SOURCE", f"http://127.0.0.1:{api.server_port}/public")
    up.reach = up.really_reach
    up.seen = seen
    yield up
    for s in both:
        s.shutdown()


def test_a_private_repository_needs_the_key(github, tmp_path, monkeypatch):
    up = github
    with pytest.raises(up.Trouble, match="put in an update key"):
        up.install()
    assert up.status()["key"] is False
    monkeypatch.setattr("sys.stdin", io.StringIO(KEY + "\n"))
    s = up.main(["key"])
    assert s["key"] and s["key_until"] == "2027-12-31"
    file = Path(up.KEY_FILE)
    assert file.read_text().strip() == KEY and stat.S_IMODE(file.stat().st_mode) == 0o600
    assert KEY not in json.dumps(s) and KEY not in (Path(up.STATE_DIR) / "state.json").read_text()
    up.install()
    assert up.status()["installed"] == "0.4.2"
    elsewhere = [x for x in up.seen if x[0] == "files"]
    assert elsewhere and all(x[2] is None for x in elsewhere)            # the key went to GitHub only
    assert up.main(["key-off"])["key"] is False and not file.exists()


def test_a_key_that_does_not_work_is_not_kept(github, monkeypatch):
    up = github
    for text, why in (("hello", "isn't a GitHub key"), ("github_pat_" + "x" * 40, "doesn't accept")):
        monkeypatch.setattr("sys.stdin", io.StringIO(text))
        with pytest.raises(up.Trouble, match=why):
            up.main(["key"])
    assert not Path(up.KEY_FILE).exists()


def offer(up, name, file, data, version="1.0.0", **more):
    up.server[file] = data
    up.server[name] = json.dumps({"version": version, "file": file, "sha256": hashlib.sha256(data).hexdigest(), **more}).encode()


def test_the_newest_apps_are_kept_here(up, tmp_path):
    here = tmp_path / "apps"
    offer(up, "windows.json", "Setup.exe", b"one")
    offer(up, "android.json", "App.apk", b"phone", code=7)
    assert up.main(["apps"])["apps"] == {"windows": "1.0.0", "android": "1.0.0"}
    assert (here / "Setup.exe").read_bytes() == b"one" and json.loads((here / "android.json").read_text())["code"] == 7
    del up.server["App.apk"]                                 # not fetched again when nothing changed
    offer(up, "windows.json", "Setup.exe", b"two", "1.0.1")
    assert up.main(["apps"])["apps"] == {"windows": "1.0.1", "android": "1.0.0"}
    assert (here / "Setup.exe").read_bytes() == b"two"
    offer(up, "windows.json", "Setup.exe", b"three", "1.0.2")
    up.server["Setup.exe"] = b"thr"                          # broken off: the one from before stays
    offer(up, "linux.json", "../evil.AppImage", b"x")
    assert up.main(["apps"])["apps"] == {"windows": "1.0.1", "android": "1.0.0"}
    assert (here / "Setup.exe").read_bytes() == b"two"
    assert sorted(p.name for p in here.iterdir()) == ["App.apk", "Setup.exe", "android.json", "windows.json"]
