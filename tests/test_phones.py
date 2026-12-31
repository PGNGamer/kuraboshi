"""Photos from phones, alerts, files shown in the page, and the address phones trust."""
import base64
import json
import ssl
import subprocess
import time

import pytest
from test_core import add, app, client, names, owner, put  # noqa: F401

from kuraboshi import push
from kuraboshi.problem import Problem

TAKEN = time.mktime((2026, 12, 24, 12, 0, 0, 0, 0, -1))


def plan(c, *items, phone="Pixel"):
    return c.post("/api/photos/plan", json={"phone": phone, "items": [{"name": n, "size": s, "taken": TAKEN} for n, s in items]})


def send(c, path, data, name=None):
    r = c.put("/api/files/part", params={"drive": "photos", "path": path, "total": len(data), "at": 0}, content=data)
    assert r.json()["done"], r.text
    return c.post("/api/photos/done", json={"name": name or path.split("/")[-1], "size": len(data), "taken": TAKEN, "path": path})


def test_each_photo_comes_once(app, owner):  # noqa: F811
    assert plan(owner, ("a.jpg", 3), ("a.jpg", 4)).json() == {"paths": ["Pixel/2026-12/a.jpg", "Pixel/2026-12/a (2).jpg"], "warm": False}
    assert send(owner, "Pixel/2026-12/a.jpg", b"abc").status_code == 200
    assert plan(owner, ("a.jpg", 3), ("a.jpg", 4)).json()["paths"] == [None, "Pixel/2026-12/a (2).jpg"]
    owner.post("/api/files/delete", json={"drive": "photos", "path": "Pixel/2026-12/a.jpg"})
    assert plan(owner, ("a.jpg", 3)).json()["paths"] == [None]          # what you deleted stays deleted
    assert owner.get("/api/photos").json()["count"] == 1


def test_a_photo_that_arrived_before_the_phone_was_cut_off(owner):  # noqa: F811
    owner.put("/api/files/part", params={"drive": "photos", "path": "Pixel/2026-12/b.jpg", "total": 3, "at": 0}, content=b"abc")
    assert plan(owner, ("b.jpg", 3)).json()["paths"] == [None]
    assert owner.get("/api/photos").json()["latest"] == ["Pixel/2026-12/b.jpg"]


def test_a_photo_that_is_not_complete_is_not_counted(owner):  # noqa: F811
    assert owner.post("/api/photos/done", json={"name": "x.jpg", "size": 5, "path": "Pixel/2026-12/x.jpg"}).status_code == 409


@pytest.mark.parametrize("name", ["../../x.jpg", "..", "a/b.jpg", "\x00", ".hidden\n.jpg"])
def test_odd_names_stay_in_the_folder(owner, name):  # noqa: F811
    path = plan(owner, (name, 3), phone="../../etc").json()["paths"][0]
    assert path.count("/") == 2 and ".." not in path.split("/") and "\n" not in path, path


def test_photos_need_the_photos_drive(app, owner):  # noqa: F811
    assert plan(add(app, owner, "Sam", "member", {"photos": 1}), ("a.jpg", 3)).status_code == 403
    kim = add(app, owner, "Kim", "member", {"photos": 2})
    plan(owner, ("a.jpg", 3))
    send(owner, "Pixel/2026-12/a.jpg", b"abc")
    assert plan(kim, ("a.jpg", 3), phone="Kim").json()["paths"] == ["Kim/2026-12/a.jpg"]      # everybody has their own


def test_the_phone_app_works_with_its_own_key(app, owner):  # noqa: F811
    paired = owner.post("/api/devices/pair", json={"name": "Olive", "password": "correct horse battery", "device": "Pixel"}).json()
    phone = client(app)
    phone.headers["Authorization"] = "Bearer " + paired["token"]
    assert plan(phone, ("a.jpg", 3)).status_code == 200
    owner.delete(f"/api/devices/{paired['id']}")
    assert plan(phone, ("a.jpg", 3)).status_code == 401


# ---- alerts ----
def test_alerts_reach_those_who_may_see_them(app, owner):  # noqa: F811
    core, sam = app.state.core, add(app, owner, "Sam", "guest")
    start = owner.get("/api/alerts").json()
    assert start == {"last": 0, "items": []}
    core.alert("Drive 1 reached 50°, the warning level.", often="warm")
    core.alert("Drive 1 reached 50°, the warning level.", often="warm")     # told once an hour at most
    got = owner.get("/api/alerts", params={"after": 0}).json()
    assert [i["text"] for i in got["items"]] == ["Drive 1 reached 50°, the warning level."]
    assert owner.get("/api/alerts", params={"after": got["last"]}).json()["items"] == []
    assert sam.get("/api/alerts", params={"after": 0}).json()["items"] == []


def test_push_only_goes_to_message_services(owner):  # noqa: F811
    for bad in ("http://web.push.apple.com/x", "https://192.168.1.1/x", "https://push.apple.com.evil.example/x", "https://web.push.apple.com:8443/x", "https://a@web.push.apple.com/x", "file:///etc/passwd", "https://web.push.apple.com/\r\nX: 1"):
        with pytest.raises(Problem):
            push.check(bad)
        assert owner.post("/api/push", json={"text": bad}).status_code == 400
    push.check("https://web.push.apple.com/QOabc-_1")
    push.check("https://fcm.googleapis.com/fcm/send/abc:def")


def test_an_alert_is_signed_and_empty(app, owner, monkeypatch, tmp_path):  # noqa: F811
    sent = []

    class Call:
        def open(self, request, timeout):
            sent.append(request)
            if "gone" in request.full_url:
                raise push.urllib.error.HTTPError(request.full_url, 410, "Gone", {}, None)
            return self

        def close(self):
            pass
    monkeypatch.setattr(push.urllib.request, "build_opener", lambda *a: Call())
    for end in ("https://web.push.apple.com/one", "https://web.push.apple.com/gone"):
        assert owner.post("/api/push", json={"text": end}).status_code == 200
    app.state.core.alert("Drive 1 reached 55°", wait=20)
    assert {r.full_url.rsplit("/", 1)[1] for r in sent} == {"one", "gone"} and all(r.data == b"" for r in sent)
    assert [r["endpoint"] for r in app.state.core.q("select * from pushes")] == ["https://web.push.apple.com/one"]
    token, key = sent[0].headers["Authorization"][len("vapid t="):].split(", k=")
    head, body, sign = token.split(".")
    dec = lambda t: base64.urlsafe_b64decode(t + "=" * (-len(t) % 4))
    assert json.loads(dec(body))["aud"] == "https://web.push.apple.com" and len(dec(sign)) == 64
    assert key == owner.get("/api/push").json()["key"] and len(dec(key)) == 65

    def number(n):          # back to openssl's own format, to have it checked by somebody else
        n = n.lstrip(b"\0")
        n = b"\0" + n if n[0] > 127 else n
        return b"\x02" + bytes([len(n)]) + n
    der = number(dec(sign)[:32]) + number(dec(sign)[32:])
    (tmp_path / "sig").write_bytes(b"\x30" + bytes([len(der)]) + der)
    (tmp_path / "text").write_text(head + "." + body)
    pem = app.state.core.data / "push.pem"
    assert pem.stat().st_mode & 0o77 == 0
    subprocess.run(["openssl", "dgst", "-sha256", "-prverify", str(pem), "-signature", str(tmp_path / "sig"), str(tmp_path / "text")], check=True)


# ---- showing files ----
def test_pictures_show_and_pages_do_not(owner):  # noqa: F811
    put(owner, "photos", "a.jpg", b"0123456789")
    put(owner, "photos", "a.html", b"<script>")
    look = lambda path, **h: owner.get("/api/files/view", params={"drive": "photos", "path": path}, headers=h)
    r = look("a.jpg")
    assert r.content == b"0123456789" and r.headers["content-type"] == "image/jpeg" and r.headers["x-content-type-options"] == "nosniff"
    for asked, got, where in (("bytes=2-4", b"234", "2-4"), ("bytes=7-", b"789", "7-9"), ("bytes=-2", b"89", "8-9"), ("bytes=5-99", b"56789", "5-9")):
        r = look("a.jpg", Range=asked)
        assert (r.status_code, r.content, r.headers["content-range"]) == (206, got, f"bytes {where}/10")
    assert look("a.jpg", Range="bytes=10-").status_code == 416
    assert look("a.html").status_code == 415 and look("../../x.jpg").status_code >= 400


# ---- the certificate ----
def test_two_certificates_on_one_door(tmp_path):
    from kuraboshi.__main__ import trusted_too

    def make(name):
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "9", "-subj", "/CN=" + name,
                        "-keyout", str(tmp_path / "k"), "-out", str(tmp_path / "c")], check=True, capture_output=True)
        return (tmp_path / "k").read_text() + (tmp_path / "c").read_text()
    (tmp_path / "own.pem").write_text(make("kuraboshi.local"))
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(tmp_path / "own.pem")
    public = tmp_path / "public.pem"
    trusted_too(server, public)

    def shown(name):
        ctx = ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        a, b, c, d = ssl.MemoryBIO(), ssl.MemoryBIO(), ssl.MemoryBIO(), ssl.MemoryBIO()
        us, them = ctx.wrap_bio(a, b, server_hostname=name), server.wrap_bio(c, d, server_side=True)
        for _ in range(6):
            for side in (us, them):
                try:
                    side.do_handshake()
                except ssl.SSLWantReadError:
                    pass
            c.write(b.read())
            a.write(d.read())
        der = us.getpeercert(True)
        return subprocess.run(["openssl", "x509", "-inform", "DER", "-noout", "-subject"], input=der, capture_output=True, check=True).stdout.decode()
    assert "kuraboshi.local" in shown("kuraboshi.a.ts.net")         # not there yet
    public.write_text(make("first"))
    assert "first" in shown("kuraboshi.a.ts.net") and "kuraboshi.local" in shown("kuraboshi.local") and "kuraboshi.local" in shown(None)
    time.sleep(0.02)
    public.write_text(make("renewed"))
    assert "renewed" in shown("kuraboshi.a.ts.net")
