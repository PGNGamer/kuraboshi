"""Checks for the Kuraboshi server core.  Run:  python -m pytest"""
import time

import pytest
from fastapi.testclient import TestClient

from kuraboshi import system
from kuraboshi.api import create_app
from kuraboshi.core import Core

H = {"X-Kuraboshi": "1"}
PW = "correct horse battery"


def client(app):
    return TestClient(app, headers=H)


@pytest.fixture
def app(tmp_path):
    return create_app(tmp_path, watch_heat=False)


@pytest.fixture
def owner(app):
    c = client(app)
    assert c.post("/api/setup", json={"name": "Olive", "password": PW}).status_code == 200
    return c


def add(app, owner, name, level, access=None):
    """Owner adds a user; the user sets a password with the code; returns their client."""
    r = owner.post("/api/users", json={"name": name, "level": level, "access": access or {}})
    assert r.status_code == 200, r.text
    c = client(app)
    assert c.post("/api/claim", json={"name": name, "code": r.json()["code"], "password": PW}).status_code == 200
    return c


def put(c, drive, path, data=b"hello"):
    return c.put("/api/files/upload", params={"drive": drive, "path": path}, content=data)


def names(c, drive, path=""):
    return [e["name"] for e in c.get("/api/files", params={"drive": drive, "path": path}).json()["entries"]]


def trash(c):
    return c.get("/api/trash").json()["items"]


# ---- accounts ----
def test_setup_only_once_and_login(app, owner):
    assert client(app).post("/api/setup", json={"name": "Evil", "password": PW}).status_code == 403
    c = client(app)
    assert c.get("/api/drives").status_code == 401
    assert c.post("/api/login", json={"name": "Olive", "password": "wrong password!"}).status_code == 401
    assert c.post("/api/login", json={"name": "olive", "password": PW}).status_code == 200
    assert len(c.get("/api/drives").json()["drives"]) == 4
    c.post("/api/logout")
    assert c.get("/api/drives").status_code == 401


def test_short_password_refused(app):
    assert client(app).post("/api/setup", json={"name": "Olive", "password": "short"}).status_code == 400


def test_wrong_tries_lock_for_a_minute(app, owner):
    c = client(app)
    for _ in range(5):
        assert c.post("/api/login", json={"name": "Olive", "password": "nope nope nope"}).status_code == 401
    assert c.post("/api/login", json={"name": "Olive", "password": PW}).status_code == 429


def test_changes_need_the_kuraboshi_header(app, owner):
    bare = TestClient(app, cookies=owner.cookies)
    assert bare.post("/api/files/folder", json={"drive": "plex", "path": "x"}).status_code == 403


def test_one_time_code_works_once(app, owner):
    r = owner.post("/api/users", json={"name": "Sam", "level": "member"}).json()
    c = client(app)
    assert c.post("/api/login", json={"name": "Sam", "password": PW}).status_code == 401  # no password yet
    assert c.post("/api/claim", json={"name": "Sam", "code": "AAAA-AAAA", "password": PW}).status_code == 401
    assert c.post("/api/claim", json={"name": "Sam", "code": r["code"], "password": PW}).status_code == 200
    assert client(app).post("/api/claim", json={"name": "Sam", "code": r["code"], "password": PW}).status_code == 401


# ---- drive access ----
def test_member_sees_only_picked_drives(app, owner):
    sam = add(app, owner, "Sam", "member", {"plex": 1, "nokaze": 2})
    assert [d["key"] for d in sam.get("/api/drives").json()["drives"]] == ["plex", "nokaze"]
    assert sam.get("/api/files", params={"drive": "photos"}).status_code == 403
    assert put(sam, "plex", "a.txt").status_code == 403       # view only
    assert put(sam, "nokaze", "a.txt").status_code == 200     # edit
    assert put(sam, "photos", "a.txt").status_code == 403     # not picked


def test_guest_can_never_change_files(app, owner):
    alex = add(app, owner, "Alex", "guest", {"plex": 2})      # even if set to Edit
    put(owner, "plex", "film.mp4")
    assert names(alex, "plex") == ["film.mp4"]
    assert alex.get("/api/files/download", params={"drive": "plex", "path": "film.mp4"}).content == b"hello"
    assert put(alex, "plex", "b.txt").status_code == 403
    assert alex.post("/api/files/delete", json={"drive": "plex", "path": "film.mp4"}).status_code == 403


@pytest.mark.parametrize("path", ["../escape.txt", "a/../../escape.txt", "..\\escape.txt", "/etc/passwd", "a/./b"])
def test_cannot_leave_the_drive(app, owner, tmp_path, path):
    r = put(owner, "plex", path)
    assert r.status_code in (400, 403) or path == "/etc/passwd"
    assert not (tmp_path / "drives" / "escape.txt").exists()
    assert not (tmp_path / "escape.txt").exists()
    if path == "/etc/passwd":  # leading slash is dropped: lands inside the drive
        assert (tmp_path / "drives" / "plex" / "etc" / "passwd").exists()


def test_download_is_never_shown_as_a_page(app, owner):
    put(owner, "plex", "page.html", b"<script>alert(1)</script>")
    r = owner.get("/api/files/download", params={"drive": "plex", "path": "page.html"})
    assert r.headers["content-type"] == "application/octet-stream"
    assert "attachment" in r.headers["content-disposition"]


# ---- trash bin ----
def test_delete_goes_to_trash_and_restores(app, owner):
    owner.post("/api/files/folder", json={"drive": "nokaze", "path": "plans"})
    put(owner, "nokaze", "plans/case.blend", b"v1")
    tid = owner.post("/api/files/delete", json={"drive": "nokaze", "path": "plans/case.blend"}).json()["trash_id"]
    assert names(owner, "nokaze", "plans") == []
    item = trash(owner)[0]
    assert (item["name"], item["kind"], item["who"], item["days_left"]) == ("case.blend", "deleted", "Olive", 30)
    assert owner.post(f"/api/trash/{tid}/restore").json()["path"] == "plans/case.blend"
    assert names(owner, "nokaze", "plans") == ["case.blend"]
    assert trash(owner) == []


def test_replacing_a_file_keeps_the_older_copy(app, owner):
    put(owner, "nokaze", "list.xlsx", b"old")
    put(owner, "nokaze", "list.xlsx", b"new")
    item = trash(owner)[0]
    assert item["kind"] == "old"
    path = owner.post(f"/api/trash/{item['id']}/restore").json()["path"]
    assert path.startswith("list (older copy, ") and path.endswith(").xlsx")
    get = lambda p: owner.get("/api/files/download", params={"drive": "nokaze", "path": p}).content
    assert get("list.xlsx") == b"new" and get(path) == b"old"  # nothing overwritten


def test_restore_never_overwrites(app, owner):
    put(owner, "plex", "a.txt", b"first")
    tid = owner.post("/api/files/delete", json={"drive": "plex", "path": "a.txt"}).json()["trash_id"]
    put(owner, "plex", "a.txt", b"second")
    assert owner.post(f"/api/trash/{tid}/restore").json()["path"] == "a (restored).txt"


def test_who_can_restore_and_empty(app, owner):
    sam = add(app, owner, "Sam", "member", {"plex": 2})
    alex = add(app, owner, "Alex", "guest", {"plex": 1})
    put(owner, "plex", "a.txt")
    put(owner, "photos", "private.jpg")
    owner.post("/api/files/delete", json={"drive": "plex", "path": "a.txt"})
    owner.post("/api/files/delete", json={"drive": "photos", "path": "private.jpg"})
    assert [i["name"] for i in trash(sam)] == ["a.txt"]         # not the Photos item
    tid = trash(sam)[0]["id"]
    assert alex.post(f"/api/trash/{tid}/restore").status_code == 403   # guests never
    assert sam.post("/api/trash/empty").status_code == 403             # members never
    assert sam.post(f"/api/trash/{tid}/restore").status_code == 200    # members by default
    # the owner switches restore off for members
    owner.put("/api/levels", json={"perm": "restore", "level": "member", "on": False})
    put(sam, "plex", "b.txt")
    tid = sam.post("/api/files/delete", json={"drive": "plex", "path": "b.txt"}).json()["trash_id"]
    assert sam.post(f"/api/trash/{tid}/restore").status_code == 403
    assert owner.post("/api/trash/empty").json()["removed"] == 2
    assert trash(owner) == []


def test_old_items_are_removed_after_keep_days(app, owner, tmp_path):
    put(owner, "plex", "a.txt")
    tid = owner.post("/api/files/delete", json={"drive": "plex", "path": "a.txt"}).json()["trash_id"]
    core = app.state.core
    core.x("update trash set at=? where id=?", time.time() - 10 * 86400, tid)
    assert trash(owner)[0]["days_left"] == 20
    assert owner.put("/api/settings", json={"keep_days": 5}).status_code == 400   # below 7
    owner.put("/api/settings", json={"keep_days": 7})
    assert trash(owner) == []
    assert not (tmp_path / "trash" / tid).exists()


# ---- users and levels ----
def test_admin_limits(app, owner):
    admin = add(app, owner, "Ada", "admin")
    assert admin.post("/api/users", json={"name": "Bo", "level": "member"}).status_code == 200
    assert admin.post("/api/users", json={"name": "Cy", "level": "admin"}).status_code == 403
    assert admin.delete("/api/users/1").status_code == 403           # the owner
    assert admin.get("/api/levels").status_code == 403
    assert put(admin, "photos", "x.jpg").status_code == 200          # admins: every drive
    owner.put("/api/levels", json={"perm": "users", "level": "admin", "on": False})
    assert admin.get("/api/users").status_code == 403
    assert owner.put("/api/levels", json={"perm": "erase", "level": "admin", "on": True}).status_code == 400


def test_removed_user_is_signed_out(app, owner):
    sam = add(app, owner, "Sam", "member", {"plex": 1})
    uid = [u for u in owner.get("/api/users").json()["users"] if u["name"] == "Sam"][0]["id"]
    owner.delete(f"/api/users/{uid}")
    assert sam.get("/api/drives").status_code == 401


# ---- heat ----
def test_heat_warning_then_shutdown(app, owner):
    core = app.state.core
    sam = add(app, owner, "Sam", "member")
    assert sam.get("/api/health").status_code == 403
    assert core.check_heat() == "ok"
    core.system.extra[2] = 6                      # drive 3: about 52
    assert core.check_heat() == "warm" and not core.system.was_shut_down
    core.system.extra[2] = 14                     # about 60
    assert core.check_heat() == "hot" and core.system.was_shut_down
    h = owner.get("/api/health").json()
    assert h["disks"][2]["state"] == "hot" and len(h["events"]) == 2
    assert owner.put("/api/settings", json={"heat_limit": 70}).status_code == 400


def test_a_drive_lost_in_a_power_cut_comes_back(tmp_path):
    first = Core(tmp_path, system.make("pretend"))
    first.x("delete from drives where key='nokaze'")
    first.con.close()
    assert [d["key"] for d in Core(tmp_path, system.make("pretend")).drives()] == ["plex", "photos", "games", "nokaze"]


def test_company_drive_gets_the_new_label_and_keeps_its_files(tmp_path):
    first = create_app(tmp_path, watch_heat=False)
    c = client(first)
    c.post("/api/setup", json={"name": "Olive", "password": PW})
    add(first, c, "Sam", "member", {"nokaze": 2})
    put(c, "nokaze", "plan.txt", b"v1")
    first.state.core.x("update drives set name='Nokaze' where key='nokaze'")      # as an older server has it
    first.state.core.con.close()
    app = create_app(tmp_path, watch_heat=False)
    c = client(app)
    c.post("/api/login", json={"name": "Sam", "password": PW})
    assert [(d["key"], d["name"]) for d in c.get("/api/drives").json()["drives"]] == [("nokaze", "Kuraboshi")]
    assert names(c, "nokaze") == ["plan.txt"] and put(c, "nokaze", "more.txt").status_code == 200
    # Somebody's own drive already has the name: the old label stays, so there are never two alike
    core = app.state.core
    core.x("update drives set name='Nokaze' where key='nokaze'")
    core.x("insert into drives values('kuraboshi','Kuraboshi','',9)")
    core.con.close()
    assert [d["name"] for d in Core(tmp_path, system.make("pretend")).drives()] == ["Plex", "Photos", "Game servers", "Nokaze", "Kuraboshi"]
