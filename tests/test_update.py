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
OTHER = "github_pat_" + "c3D4" * 10        # a good key, but not for this repository


@pytest.fixture
def github(up, tmp_path, monkeypatch):
    """Stands in for GitHub's private side, and for the other place it sends people to for the files."""
    release(up, tmp_path, "0.4.2")
    files, seen = up.server, []
    up.hub = {"private": True, "moved": False}

    class Answers(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.server.what, self.path, self.headers.get("Authorization"), self.headers.get("Accept")))
            names = sorted(files)
            if self.server.what == "files":
                return self.say(200, files[names[int(self.path[1:])]])
            name = self.path.rsplit("/", 1)[1]
            if self.path.startswith("/public/"):
                return self.say(404, b"") if up.hub["private"] else self.say(200, files[name])
            given = self.headers.get("Authorization")
            if given and given not in ("Bearer " + KEY, "Bearer " + OTHER):
                return self.say(401, b"{}")
            if up.hub["private"] and given != "Bearer " + KEY:
                return self.say(404, b"{}")
            if up.hub["moved"] and not self.path.startswith("/new"):
                return self.say(301, b"", {"Location": f"http://127.0.0.1:{api.server_port}/new{self.path}"})
            if name == "repo":
                return self.say(200, json.dumps({"private": up.hub["private"]}).encode())
            if name == "latest":
                return self.say(200, json.dumps({"assets": [{"name": n, "id": i} for i, n in enumerate(names)]}).encode(),
                                {"GitHub-Authentication-Token-Expiration": "2027-12-31 08:00:00 UTC"})
            return self.say(302, b"", {"Location": f"http://127.0.0.1:{store.server_port}/{name}"})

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
    monkeypatch.setattr(up, "GITHUB", f"http://127.0.0.1:{api.server_port}/")
    monkeypatch.setattr(up, "REPO", f"http://127.0.0.1:{api.server_port}/repo")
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
    assert s["key"] and s["key_until"] == "2027-12-31" and s["key_sure"] is True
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


def run_again(up):       # each run of the updater asks anew
    up._release.clear()
    return up


def test_a_wrong_key_shows_when_the_repository_becomes_private(github, tmp_path, monkeypatch):
    up = github
    up.hub["private"] = False
    monkeypatch.setattr("sys.stdin", io.StringIO(OTHER))
    s = up.main(["key"])
    assert s["key"] and s["key_sure"] is False              # a public repository opens for any key
    up.hub["private"] = True
    with pytest.raises(up.Trouble, match="may not read"):
        run_again(up).install()
    assert "may not read" in up.status()["key_error"]
    monkeypatch.setattr("sys.stdin", io.StringIO(KEY))
    s = run_again(up).main(["key"])
    assert s["key_sure"] and s["key_error"] is None
    run_again(up).install()
    assert up.status()["installed"] == "0.4.2"


def test_a_public_repository_does_not_need_a_good_key(github, monkeypatch):
    up = github
    up.hub["private"] = False
    monkeypatch.setattr("sys.stdin", io.StringIO(KEY))
    up.main(["key"])
    Path(up.KEY_FILE).write_text("github_pat_" + "x" * 40)   # ran out
    run_again(up).install()
    s = up.status()
    assert s["installed"] == "0.4.2" and "doesn't accept" in s["key_error"]


def test_a_new_name_for_the_repository(github, monkeypatch):
    up = github
    monkeypatch.setattr("sys.stdin", io.StringIO(KEY))
    up.main(["key"])
    up.hub["moved"] = True
    run_again(up).install()
    assert up.status()["installed"] == "0.4.2"
    assert all(x[2] is None for x in up.seen if x[0] == "files")


def test_going_back_keeps_the_updater_that_knows_the_key(github, tmp_path, monkeypatch):
    up = github
    old, tools = tmp_path / "home" / "versions" / "0.4.1" / "system" / "bin", tmp_path / "bin"
    for name in ("kuraboshi-update", "kuraboshi-helper", "kuraboshi-cert"):
        (old / name).write_text("from before there was a key")
    monkeypatch.setattr("sys.stdin", io.StringIO(KEY))
    up.main(["key"])
    up.install()
    up.back()
    assert up.status()["installed"] == "0.4.1" and (tools / "kuraboshi-cert").read_text().startswith("from before")
    assert all("update-key" in (tools / name).read_text() for name in ("kuraboshi-update", "kuraboshi-helper"))
    up.forget_key()
    up.apply("0.4.1")
    assert (tools / "kuraboshi-update").read_text().startswith("from before")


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
    assert "damaged" in up.status()["apps_error"] and up.status()["apps_busy"] is False
