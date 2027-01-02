"""Downloading a whole folder as a zip file."""
import io
import os
import shutil
import subprocess
import threading
import time
import zipfile

import httpx
import pytest
import uvicorn
from test_core import PW, add, app, client, owner, put  # noqa: F401

from kuraboshi import folderzip


def get(c, drive, path):
    return c.get("/api/files/download-folder", params={"drive": drive, "path": path})


def test_a_folder_comes_as_a_zip_with_everything_in_it(app, owner):  # noqa: F811
    big = os.urandom(3_500_000)
    put(owner, "plex", "Trips/Été 2026/big film.mkv", big)
    put(owner, "plex", "Trips/note.txt", b"hi")
    put(owner, "plex", "Trips/nothing.txt", b"")
    put(owner, "plex", "outside.txt", b"no")
    owner.post("/api/files/folder", json={"drive": "plex", "path": "Trips/empty"})
    r = get(owner, "plex", "Trips")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert r.headers["content-disposition"] == "attachment; filename*=utf-8''Trips.zip"
    assert "sandbox" in r.headers["content-security-policy"] and "content-length" not in r.headers
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert z.testzip() is None
    assert sorted(z.namelist()) == ["Trips/", "Trips/empty/", "Trips/note.txt", "Trips/nothing.txt", "Trips/Été 2026/", "Trips/Été 2026/big film.mkv"]
    assert z.read("Trips/Été 2026/big film.mkv") == big and z.read("Trips/note.txt") == b"hi"
    inner = get(owner, "plex", "Trips/Été 2026")
    assert inner.headers["content-disposition"].endswith("''%C3%89t%C3%A9%202026.zip")
    assert zipfile.ZipFile(io.BytesIO(inner.content)).namelist() == ["Été 2026/", "Été 2026/big film.mkv"]


def test_only_folders_you_may_open(app, owner):  # noqa: F811
    put(owner, "photos", "trip/a.jpg")
    put(owner, "plex", "films/a.mkv")
    alex = add(app, owner, "Alex", "guest", {"plex": 1})
    assert get(alex, "plex", "films").status_code == 200        # view only is enough
    assert get(alex, "photos", "trip").status_code == 403
    assert get(client(app), "plex", "films").status_code == 401
    assert get(owner, "plex", "gone").status_code == 404
    assert get(owner, "plex", "films/a.mkv").status_code == 404
    for path in ("", "/", "..", "films/../..", ".kura-trash", ".kura-store"):
        assert get(owner, "plex", path).status_code in (400, 403), path


def unzip(folder, hidden=()):
    return zipfile.ZipFile(io.BytesIO(b"".join(folderzip.pieces(folder, "F", hidden))))


@pytest.mark.skipif(os.name == "nt", reason="links and odd names need Linux")
def test_links_are_not_followed_and_are_named(tmp_path):
    (tmp_path / "secret").mkdir()
    (tmp_path / "secret" / "key").write_text("secret")
    f = tmp_path / "f"
    (f / ".kura-trash").mkdir(parents=True)
    (f / ".kura-trash" / "old").write_text("old")
    (f / "ok.txt").write_text("ok")
    os.utime(f / "ok.txt", (0, 0))                     # older than a zip file can say
    (f / "a").symlink_to(tmp_path / "secret")
    (f / "b").symlink_to(tmp_path / "secret" / "key")
    os.mkfifo(f / "pipe")                              # would wait forever
    with open(os.fsencode(f) + b"/caf\xe9.txt", "w") as odd:
        odd.write("odd")
    z = unzip(f, (".kura-trash",))
    assert sorted(z.namelist()) == ["F/", "F/Not in this zip.txt", "F/caf\ufffd.txt", "F/ok.txt"]
    said = z.read("F/Not in this zip.txt").decode().split("\n\n")[1].split()
    assert sorted(said) == ["a", "b", "pipe"]


def test_a_file_that_grows_or_shrinks_while_it_is_read(tmp_path):
    (tmp_path / "log").write_bytes(b"x" * 3_000_000)
    (tmp_path / "cut").write_bytes(b"y" * 3_000_000)
    out = []
    for piece in folderzip.pieces(tmp_path, "F"):
        if not out:                                    # the first piece is from "cut"
            os.truncate(tmp_path / "cut", 2_000_000)
        with open(tmp_path / "log", "ab") as log:
            log.write(b"z" * 100)
        out.append(piece)
    z = zipfile.ZipFile(io.BytesIO(b"".join(out)))
    assert z.testzip() is None and len(z.read("F/log")) >= 3_000_000 and len(z.read("F/cut")) < 3_000_000


@pytest.mark.skipif(not shutil.which("unzip"), reason="needs unzip")
def test_other_programs_can_open_it(tmp_path):
    f = tmp_path / "f"
    (f / "in").mkdir(parents=True)
    (f / "in" / "a.bin").write_bytes(os.urandom(2_000_000))
    (tmp_path / "f.zip").write_bytes(b"".join(folderzip.pieces(f, "F")))
    r = subprocess.run(["unzip", "-t", str(tmp_path / "f.zip")], capture_output=True, text=True)
    assert r.returncode == 0 and "No errors" in r.stdout, r.stdout


@pytest.fixture
def real(app):  # noqa: F811
    """The real web server, because a made-up one can't show a download that breaks off."""
    s = uvicorn.Server(uvicorn.Config(app, port=0, log_level="critical"))
    run = threading.Thread(target=s.run, daemon=True)
    run.start()
    while not s.started:
        time.sleep(0.02)
    with httpx.Client(base_url="http://127.0.0.1:%d" % s.servers[0].sockets[0].getsockname()[1], headers={"X-Kuraboshi": "1"}) as c:
        c.post("/api/setup", json={"name": "Olive", "password": PW}).raise_for_status()
        yield c
    s.should_exit = True
    run.join(10)


def test_a_folder_that_breaks_off_does_not_look_finished(app, real, monkeypatch):  # noqa: F811
    def broken(*a):
        yield b"PK"
        raise OSError(5, "the drive stopped answering")
    put(real, "plex", "films/a.mkv")
    monkeypatch.setattr(folderzip, "pieces", broken)
    with pytest.raises(httpx.RemoteProtocolError):
        get(real, "plex", "films")


def test_giving_up_half_way_closes_the_files(app, real, monkeypatch):  # noqa: F811
    closed = threading.Event()

    def endless(*a):
        try:
            while True:
                yield b"x" * (1 << 20)
        finally:
            closed.set()
    put(real, "plex", "films/a.mkv")
    monkeypatch.setattr(folderzip, "pieces", endless)
    with real.stream("GET", "/api/files/download-folder", params={"drive": "plex", "path": "films"}) as r:
        next(r.iter_raw())
    assert closed.wait(10)
