"""Uploads that go on where they stopped, and the check that says why it is slow."""
import os
import time

import pytest
from test_core import add, app, names, owner, trash  # noqa: F401
from test_linux import own, rig  # noqa: F401

from kuraboshi import check

FILE = os.urandom(300_000)


def piece(c, at, data, path="film.mkv", total=len(FILE), stamp="1", drive="plex"):
    return c.put("/api/files/part", params={"drive": drive, "path": path, "total": total, "at": at, "stamp": stamp}, content=data)


def have(c, path="film.mkv", total=len(FILE), stamp="1", drive="plex"):
    return c.get("/api/files/part", params={"drive": drive, "path": path, "total": total, "stamp": stamp})


def test_an_upload_goes_on_where_it_stopped(app, owner, tmp_path):  # noqa: F811
    assert have(owner).json() == {"have": 0}
    assert piece(owner, 0, FILE[:100_000]).json() == {"have": 100_000, "done": False}
    assert names(owner, "plex") == []                               # nothing half finished shows up
    app.state.core.prepare_storage()                                # the server restarts
    assert have(owner).json() == {"have": 100_000}
    assert piece(owner, 0, FILE[:100_000]).json() == {"have": 100_000, "done": False}   # a piece sent twice changes nothing
    assert piece(owner, 100_000, FILE[100_000:]).json() == {"have": 300_000, "done": True}
    assert owner.get("/api/files/download", params={"drive": "plex", "path": "film.mkv"}).content == FILE
    assert have(owner).json() == {"have": 0}


def test_a_changed_file_and_another_person_start_over(app, owner):  # noqa: F811
    sam = add(app, owner, "Sam", "member", {"plex": 2})
    piece(owner, 0, FILE[:1000])
    assert have(owner, stamp="2").json() == {"have": 0}
    assert have(sam).json() == {"have": 0}


def test_pieces_need_the_right_to_change_files(app, owner):  # noqa: F811
    sam = add(app, owner, "Sam", "member", {"plex": 1})
    assert have(sam).status_code == 403 and piece(sam, 0, b"x").status_code == 403
    assert have(owner, path="../../x").status_code in (400, 403, 404)


def test_too_much_and_too_big_are_refused(owner):  # noqa: F811
    assert piece(owner, 0, b"x" * 11, total=10).status_code == 400
    assert names(owner, "plex") == []
    assert have(owner, total=1 << 49).status_code == 507
    assert piece(owner, 0, b"", path="empty.txt", total=0).json()["done"]
    assert names(owner, "plex") == ["empty.txt"]


def test_replacing_with_pieces_keeps_the_older_copy(owner):  # noqa: F811
    piece(owner, 0, b"old", total=3)
    assert piece(owner, 0, b"new!", total=4, stamp="2").json()["done"]
    assert [t["kind"] for t in trash(owner)] == ["old"]


def test_unfinished_uploads_are_cleared_after_a_week(app, owner):  # noqa: F811
    piece(owner, 0, b"abc")
    core = app.state.core
    part = next(p for p in core.drive_dir.parent.rglob("part-*"))
    os.utime(part, (time.time() - 8 * 86400,) * 2)
    core.prepare_storage()
    assert not part.exists()


def test_the_line_test_keeps_nothing(owner):  # noqa: F811
    assert owner.put("/api/check/line", content=b"x" * 5000).json() == {"got": 5000}
    assert len(owner.get("/api/check/line").content) == 100 << 20


DISKS = [{"name": f"Drive {i + 1}", "model": "ST1200", "serial": f"S{i}", "path": f"/dev/sd{'abcd'[i]}"} for i in range(4)]


def found(**more):
    return {"state": "done", "at": time.time(), "uptime": 90_000, "network": {"name": "eno1", "wifi": False, "speed": 2500, "packets": 10**6, "errors": 0, "dropped": 0},
            "complaints": {"count": 0, "by": {}, "last": []}, "pools": [{"name": "kura", "health": "ONLINE", "full": 10, "busy": None, "members": []}],
            "drives": {f"sd{x}": {"read": 200, "wait": 4, "worst": 40, "pool": "kura", "cache": "write back"} for x in "abcd"}, "writes": {"kura": 400}, **more}


def words(f, events=()):
    return [w["text"] for w in check.words(f, DISKS, list(events)) if w["level"] != "ok"]


def test_nothing_wrong_says_so():
    assert words(found()) == []


@pytest.mark.parametrize("more, says", [
    ({"network": {"name": "e", "wifi": False, "speed": 100, "packets": 1, "errors": 0, "dropped": 0}}, "only runs at 100 Mbit"),
    ({"complaints": {"count": 5, "by": {"sdb": 5}, "last": []}}, "Drive 2 (ST1200, serial S1) stopped answering"),
    ({"complaints": {"count": 9, "by": {"mpt2sas_cm0": 9}, "last": []}}, "controller card"),
    ({"writes": {"kura": 12}}, "only writes 12 MB"),
    ({"sharing": [{"from": "100.80.1.2", "tailscale": True}, {"from": "192.168.50.7", "tailscale": False}]}, "through Tailscale (100.80.1.2)"),
    ({"uptime": 300}, "started only 5 minutes ago"),
])
def test_the_reason_is_named(more, says):
    assert any(says in t for t in words(found(**more)))


def test_one_slow_drive_and_a_cache_that_stays_off():
    f = found()
    f["drives"]["sdc"].update(read=40)
    f["drives"]["sda"]["cache"] = "write through"
    said = " ".join(words(f))
    assert "Drive 3 (ST1200, serial S2) is much slower" in said and "write cache of 1 drives" in said


def test_a_shutdown_from_heat_comes_first():
    said = words(found(uptime=300), [{"at": time.time() - 600, "text": "Drive 1 reached 55°, at the 55° limit. Shutting down safely."}])
    assert "because of heat" in said[0] and len(said) == 1


def test_check_from_the_page(rig):  # noqa: F811
    app_, helper, c, _ = rig
    own(c)
    real = helper.__class__.__call__
    helper.__class__.__call__ = lambda self, *a, **k: found() if a[0] == "check-result" else real(self, *a, **k)
    try:
        assert c.post("/api/check").json()["words"][0]["level"] == "ok"
    finally:
        helper.__class__.__call__ = real
    assert ("check",) in helper.calls


# ---- a connection that dies without saying so ----
def running(app):  # noqa: F811
    import socket
    import threading

    import uvicorn
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
    threading.Thread(target=lambda: server.run(sockets=[s]), daemon=True).start()
    while not server.started:
        time.sleep(0.02)
    return server, s.getsockname()[1]


def test_a_new_connection_takes_over_from_a_dead_one(app, owner):  # noqa: F811
    import http.client
    import socket
    big = os.urandom(12 << 20)
    server, port = running(app)
    try:
        cookie = "; ".join(f"{c.name}={c.value}" for c in owner.cookies.jar)
        head = {"X-Kuraboshi": "1", "Cookie": cookie}
        url = f"/api/files/part?drive=plex&path=big.bin&total={len(big)}&stamp=1"
        dead = socket.create_connection(("127.0.0.1", port))
        dead.sendall(f"PUT {url}&at=0 HTTP/1.1\r\nHost: x\r\nX-Kuraboshi: 1\r\nCookie: {cookie}\r\nContent-Length: {len(big)}\r\n\r\n".encode() + big[:9 << 20])

        def ask(method, path, body=None):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
            c.request(method, path, body, head)
            r = c.getresponse()
            import json
            return r.status, json.loads(r.read())
        end = time.time() + 10
        while (have := ask("GET", url)[1]["have"]) < 8 << 20 and time.time() < end:
            time.sleep(0.05)
        assert have >= 8 << 20                                  # the rest is still on its way, and never comes
        assert ask("PUT", f"{url}&at={have}", big[have:]) == (200, {"have": len(big), "done": True})
        try:
            dead.sendall(b"!" * (3 << 20))                       # the old one wakes up after all
            dead.recv(1000)
        except OSError:
            pass
        assert owner.get("/api/files/download", params={"drive": "plex", "path": "big.bin"}).content == big
        assert names(owner, "plex") == ["big.bin"] and ask("GET", url)[1]["have"] == 0
    finally:
        server.should_exit = True


def test_a_quiet_connection_is_given_up(app, owner, monkeypatch):  # noqa: F811
    import socket

    from kuraboshi import api
    monkeypatch.setattr(api, "QUIET", 0.5)
    server, port = running(app)
    try:
        cookie = "; ".join(f"{c.name}={c.value}" for c in owner.cookies.jar)
        s = socket.create_connection(("127.0.0.1", port), timeout=10)
        s.sendall(f"PUT /api/files/part?drive=plex&path=a.bin&total=1000&at=0 HTTP/1.1\r\nHost: x\r\nX-Kuraboshi: 1\r\nCookie: {cookie}\r\nContent-Length: 1000\r\n\r\nabc".encode())
        assert b" 408 " in s.recv(1000)
        assert owner.get("/api/files/part", params={"drive": "plex", "path": "a.bin", "total": 1000}).json() == {"have": 3}
    finally:
        server.should_exit = True
