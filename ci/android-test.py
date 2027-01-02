"""Uses the Android app on a virtual phone against a real Kuraboshi in practice mode.
python ci/android-test.py APP.apk PICTURES     (a started emulator, and adb)
"""
import asyncio
import base64
import hashlib
import io
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import uvicorn  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

from kuraboshi.api import create_app  # noqa: E402

APK, PICTURES = sys.argv[1], Path(sys.argv[2])
PKG, PW = "io.github.pgngamer.kuraboshi", "correct-horse-battery"
PICTURES.mkdir(parents=True, exist_ok=True)
WORK = Path(tempfile.mkdtemp())
started = time.time()


def say(text):
    print(f"[{time.time() - started:4.0f}s] {text}", flush=True)


def adb(*args, check=True, raw=False):
    done = subprocess.run(["adb", *args], capture_output=True, timeout=120)
    if check and done.returncode:
        raise RuntimeError(f"adb {args}: {done.stderr.decode()} {done.stdout.decode()}")
    return done.stdout if raw else done.stdout.decode(errors="replace")


def sh(command, check=True):
    return adb("shell", command, check=check)


SDK = int(sh("getprop ro.build.version.sdk"))


def picture(name):
    data = adb("exec-out", "screencap", "-p", raw=True)
    (PICTURES / f"{SDK}-{name}.png").write_bytes(data)


def nodes():
    sh("uiautomator dump /sdcard/ui.xml", check=False)
    text = adb("exec-out", "cat", "/sdcard/ui.xml", check=False)
    # As plain dictionaries: an empty XML element counts as false, which made "is it there" say no
    return [dict(n.attrib) for n in ET.fromstring(text[text.index("<?xml"):]).iter("node")]


def label(n):
    return " ".join(x for x in (n.get("text"), n.get("content-desc")) if x)


def find(what, exact=False):
    rx = re.compile(re.escape(what) if exact else what, re.I)
    if exact:
        return next((n for n in nodes() if rx.fullmatch(n.get("text") or "") or rx.fullmatch(n.get("content-desc") or "")), None)
    return next((n for n in nodes() if rx.search(label(n))), None)


def until(what, seconds, check):
    end, problem = time.time() + seconds, None
    while time.time() < end:
        try:
            got = check()
            if got is not None and got is not False:
                return got
        except (ValueError, ET.ParseError, RuntimeError, OSError) as exc:
            problem = exc
        time.sleep(1)
    picture("stuck")
    try:
        print("on the screen:", [label(n) for n in nodes() if label(n)])
    except Exception as exc:
        print(exc)
    print("the app:", sh("logcat -d -s Kuraboshi:V cr_AwContents:V chromium:V | tail -60", check=False))
    print("the server:", "\n".join(ASKED[-40:]))
    print(sh("logcat -d -t 400 | grep -iE 'kuraboshi|AndroidRuntime|chromium|JobScheduler' | grep -v NodeInfoDumper | tail -60", check=False))
    raise SystemExit(f"FAILED: {what} ({problem!r})")


def tap(what, seconds=30, exact=False):
    n = until(f"'{what}' to tap", seconds, lambda: find(what, exact))
    a, b, c, d = map(int, re.findall(r"\d+", n.get("bounds")))
    sh(f"input tap {(a + c) // 2} {(b + d) // 2}")


def write(field, text):
    tap(field, exact=True)
    time.sleep(1)
    sh("input keyevent 123; input keyevent " + "67 " * 40)       # to the end, then take it all away
    sh(f"input text '{text}'")
    sh("input keyevent 111")        # puts the keyboard away


def certificate(name):
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "30", "-subj", "/CN=kuraboshi.local",
                    "-keyout", str(WORK / f"{name}.key"), "-out", str(WORK / f"{name}.pem")], check=True, capture_output=True)
    return name


ASKED = []
SLOWLY = []


def noted(app):
    """Remembers what was asked and answered, to read when something is stuck."""
    async def wrap(scope, receive, send):
        if scope["type"] != "http":
            return await app(scope, receive, send)
        line = f"{time.time() - started:6.1f} {scope['method']} {scope['path']}"
        ASKED.append(line + " ...")
        spot = len(ASKED) - 1

        async def paced():
            if SLOWLY and scope["method"] == "PUT":
                await asyncio.sleep(0.002)
            return await receive()

        async def out(message):
            if message["type"] == "http.response.start":
                ASKED[spot] = f"{line} {message['status']} at {time.time() - started:.1f}"
            await send(message)
        await app(scope, paced, out)
    return wrap


class Running:
    def __init__(self, app):
        self.app = app

    def start(self, cert="good"):
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="0.0.0.0", port=8443, ssl_keyfile=str(WORK / f"{cert}.key"), ssl_certfile=str(WORK / f"{cert}.pem"),
                                                    log_level="warning", timeout_graceful_shutdown=1))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        while not self.server.started:
            time.sleep(0.1)

    def stop(self):
        self.server.should_exit = True
        self.thread.join(20)


def photo(name, color, where="DCIM/Camera"):
    """A picture that knows where it was taken: Android takes that out for apps that don't ask properly."""
    exif = Image.Exif()
    exif.get_ifd(0x8825).update({1: "N", 2: (38.0, 24.0, 30.0), 3: "W", 4: (121.0, 22.0, 12.0)})
    b = io.BytesIO()
    Image.new("RGB", (1200, 900), color).save(b, "JPEG", exif=exif)
    return put(name, b.getvalue(), where)


def put(name, data, where="DCIM/Camera"):
    (WORK / name).write_bytes(data)
    sh(f"mkdir -p /sdcard/{where}")
    adb("push", str(WORK / name), f"/sdcard/{where}/{name}")
    sh("content call --uri content://media/ --method scan_volume --arg external_primary", check=False)
    return data


def build(name, version, key):
    """The app itself, but with another version and a place of our own to look for new ones."""
    java = os.environ.get("JAVA_HOME_17_X64")
    env = {**os.environ, "APP_VERSION": version, "KEYSTORE": str(WORK / key), "KEYSTORE_PASSWORD": "throwaway",
           "TEST_UPDATES": "https://10.0.2.2:8444/", "TEST_UPDATES_CERT": str(WORK / "updates.pem")}
    if java:
        env.update(JAVA_HOME=java, PATH=f"{java}/bin:{env['PATH']}")
    if not (WORK / key).exists():
        subprocess.run(["keytool", "-genkeypair", "-keystore", str(WORK / key), "-storepass", "throwaway", "-alias", "k", "-keyalg", "RSA", "-keysize", "2048",
                        "-validity", "99", "-dname", "CN=" + key], check=True, capture_output=True, env=env)
    (WORK / name).mkdir()
    done = subprocess.run(["bash", str(Path(__file__).resolve().parents[1] / "android" / "build.sh"), str(WORK / name / "Kuraboshi-Android.apk")], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    return WORK / name


def updates():
    """The app gets its own new versions: refuses what isn't ours, asks at most once, and then does it by itself."""
    import http.server
    import shutil
    import ssl
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "30", "-subj", "/CN=updates", "-addext", "subjectAltName=IP:10.0.2.2",
                    "-keyout", str(WORK / "updates.key"), "-out", str(WORK / "updates.pem")], check=True, capture_output=True)
    old, new, newer, wrong = build("old", "1.9.0", "ours"), build("new", "2.0.0", "ours"), build("newer", "2.1.0", "ours"), build("wrong", "3.0.0", "theirs")
    place = WORK / "place"

    def offer(what, **change):
        shutil.rmtree(place, ignore_errors=True)
        shutil.copytree(what, place)
        if change:
            import json
            (place / "android.json").write_text(json.dumps({**json.loads((place / "android.json").read_text()), **change}))

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a):
            super().__init__(*a, directory=str(place))

        def log_message(self, *a):
            pass
    offer(old)
    server = http.server.ThreadingHTTPServer(("0.0.0.0", 8444), Quiet)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(WORK / "updates.pem", WORK / "updates.key")
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    version = lambda: re.search(r"versionName=(\S+)", sh(f"dumpsys package {PKG}"))[1]
    adb("uninstall", PKG)
    adb("install", str(old / "Kuraboshi-Android.apk"))
    sh(f"am start -W -n {PKG}/.MainActivity")
    until("the first screen", 60, lambda: find("Connect to Kuraboshi"))
    write("Address", "10.0.2.2:8443")
    write("Name", "Olive")
    write("Password", PW)
    tap("Connect", exact=True)
    until("the page opens", 90, lambda: find("All good"))
    tap("More", exact=True)
    until("it says which version it is", 30, lambda: find("App version 1.9.0"))

    def down():
        sh("input swipe 500 1500 500 500 200")
        time.sleep(1)
    down()
    tap("Look for a new version")
    until("there is nothing new", 30, lambda: find("You have the newest version"))
    offer(new, sha256="0" * 64)
    tap("Look for a new version")
    tap("Install 2.0.0")
    until("a damaged one is refused", 40, lambda: find("damaged"))
    offer(wrong)
    tap("Install 2.0.0")         # it looks again first, and finds the wrong one
    until("one signed by somebody else is refused", 40, lambda: find("isn't signed with Kuraboshi's key"))
    picture("9-refused")
    assert version() == "1.9.0"
    say("A damaged and a wrongly signed version are refused")
    offer(new)
    tap("Install 3.0.0")
    end, asked, allowed = time.time() + 150, [], 0
    while version() != "2.0.0" and time.time() < end:       # Android's own questions, as a person would answer them
        try:
            for what in ("^Settings$", "Allow from this source", "^Update$", "^Install$"):
                if "Allow from" in what and any("Allow" in a for a in asked):
                    continue
                if n := find(what):
                    asked.append(label(n))
                    picture("9-asked" + str(len(asked)))
                    tap(what, 5)
                    time.sleep(2)
                    allowed = time.time() if "Allow from" in what else 0
                    break
            else:       # Android goes on by itself once it is allowed. If not, a person would go back.
                if allowed and time.time() - allowed > 15 and find("Allow from this source"):
                    allowed = time.time()
                    sh("input keyevent 4")
        except (ValueError, ET.ParseError):
            pass
        time.sleep(1)
    if version() != "2.0.0":
        picture("stuck")
        print("on the screen:", [label(n) for n in nodes() if label(n)])
        print("the app:", sh("logcat -d | grep -E ' Kuraboshi *:|PackageInstaller|InstallStaging|PackageManager.*kuraboshi|ActivityTaskManager.*(Install|kuraboshi)|BroadcastQueue|Background activity' | tail -50", check=False))
    assert version() == "2.0.0", f"Still {version()}. Android asked: {asked}"
    say(f"Updated with one tap. Android asked: {asked or 'nothing'}")
    until("its background work goes on without being opened", 40, lambda: re.search(r"/5\b", sh(f"dumpsys jobscheduler {PKG}")))
    sh(f"am start -W -n {PKG}/.MainActivity")
    until("still connected after the update", 90, lambda: find("All good"))
    offer(newer)
    sh("input keyevent 3")
    time.sleep(3)
    sh(f"cmd jobscheduler run -f {PKG} 5", check=False)
    if SDK >= 31:
        until("the next one goes in by itself, with the app closed", 90, lambda: version() == "2.1.0")
        # Android closes the old one a moment after the new version shows, which can take a just opened app with it.
        time.sleep(8)
        sh(f"am start -W -n {PKG}/.MainActivity")
        until("still connected after that", 90, lambda: find("All good"))
        say("The next version went in by itself")
    crash = sh("logcat -d -b crash | grep kuraboshi", check=False)
    assert not crash, crash


def main():
    app = create_app(WORK / "data", "pretend")
    core = app.state.core
    owner = TestClient(app, headers={"X-Kuraboshi": "1"})
    owner.post("/api/setup", json={"name": "Olive", "password": PW}).raise_for_status()
    certificate("good"), certificate("other")
    run = Running(noted(app))
    run.start()
    photos = core.drive_dir / "photos"
    there = lambda name: next(iter(photos.rglob(name)), None)
    same = lambda name, data: (p := there(name)) and hashlib.sha256(p.read_bytes()).digest() == hashlib.sha256(data).digest()

    sh("settings put global window_animation_scale 0; settings put global transition_animation_scale 0; settings put global animator_duration_scale 0; svc power stayon true; input keyevent 82")
    sh("settings put global captive_portal_mode 0")       # the test PCs can't always reach what Android checks Wi-Fi with
    first = photo("one.jpg", "teal")
    chat = photo("chat.jpg", "gray", "Download")
    adb("install", "-r", APK)
    sh(f"am start -W -n {PKG}/.MainActivity")
    until("the first screen", 60, lambda: find("Connect to Kuraboshi"))
    picture("1-connect")
    write("Address", "10.0.2.2:8443")
    write("Name", "Olive")
    write("Password", "wrong-password")
    assert not find("wrong-password"), "The password has to be hidden while it is typed."
    tap("Connect", exact=True)
    until("a wrong password is explained", 40, lambda: find("password"  ) and find("wrong|right|match|incorrect|isn't"))
    picture("2-wrong")
    write("Password", PW)
    tap("Connect", exact=True)
    until("the page opens, signed in", 90, lambda: find("All good"))
    time.sleep(2)
    picture("3-home")
    say("Connected, and signed in with the phone's own key")

    sh("svc wifi disable; svc data enable")
    mobile = lambda: re.search(r"Active default network: \d", sh("dumpsys connectivity | grep 'Active default'")) and "WIFI" not in sh("dumpsys connectivity | grep -m1 'NetworkAgentInfo{'")
    end = time.time() + 60
    while not mobile() and time.time() < end:
        time.sleep(2)
    only_mobile = bool(mobile())
    if not only_mobile:         # some virtual phones never get it
        say("SKIPPED waiting for Wi-Fi: this virtual phone has no mobile data")
        sh("svc wifi enable; svc data disable")
    time.sleep(3)
    if os.environ.get("ONLY_OPEN"):
        for i in range(25):
            sh(f"am force-stop {PKG}")
            sh(f"am start -W -n {PKG}/.MainActivity")
            t = time.time()
            until(f"the page opens, time {i}", 80, lambda: find("All good"))
            say(f"open {i}: {time.time() - t:.0f} seconds")
            if time.time() - t > 12:
                print("the app:", sh("logcat -d -s Kuraboshi:V cr_AwContents:V chromium:V | tail -40", check=False))
                print("the server:", "\n".join(ASKED[-45:]))
            sh("logcat -c", check=False)
        return
    tap("Backup", exact=True)
    tap("Photos and videos")
    tap("Allow all|^Allow$|While using", 40)
    if only_mobile:
        until("it waits on mobile data", 60, lambda: find("Waiting for Wi-Fi"))
        assert not there("one.jpg")
    sh("svc wifi enable; svc data disable")        # and from here on there is only Wi-Fi
    for _ in range(6):          # some virtual phones only join after being asked again
        end = time.time() + 20
        while time.time() < end and not (on := bool(re.search(r"WIFI CONNECTED|Transports: WIFI", sh("dumpsys connectivity | grep 'NetworkAgentInfo{'", check=False)))):
            time.sleep(1)
        if on:
            break
        sh("svc wifi disable; sleep 2; svc wifi enable")
    if not on:
        say("SKIPPED Wi-Fi: this virtual phone never gets it, so it goes on over mobile data")
        sh("svc data enable")
        tap("Use mobile data")
    until("the photo arrives by itself once there is Wi-Fi", 180, lambda: same("one.jpg", first))
    assert not there("chat.jpg"), "Only the camera and pictures folders are backed up."
    until("the page says so", 30, lambda: find("Backed up"))
    time.sleep(2)
    picture("4-backup")
    say("A photo is on the server, complete with the place it was taken")

    film = put("film.mp4", os.urandom(300 << 20))
    half = lambda: next((p for p in core.store.rglob("part-*") if 20 << 20 < p.stat().st_size < 260 << 20), None)
    SLOWLY.append(1)            # so there is time to pull the plug in the middle
    sh(f"cmd jobscheduler run -f {PKG} 1", check=False)
    end = time.time() + 120
    while not half() and time.time() < end:
        time.sleep(0.05)
    assert half(), "The video never started to arrive."
    run.stop()
    SLOWLY.clear()
    kept = half() and half().stat().st_size
    time.sleep(6)
    run.start()
    until("the video goes on after the server was gone", 180, lambda: same("film.mp4", film))
    say(f"A video of {len(film) >> 20} MB went on after the server stopped at {(kept or 0) >> 20} MB")

    sh("input keyevent 3")
    later = photo("later.jpg", "orange")
    until("a new photo backs up by itself, with the app closed", 300, lambda: same("later.jpg", later))
    say("A new photo was backed up by itself, with the app closed")

    sh(f"am start -W -n {PKG}/.MainActivity")
    tap("More", exact=True)
    tap("Alerts", 30)
    if SDK >= 33:
        tap("^Allow$", 30)
    time.sleep(4)
    picture("5-more")
    assert "/3" in sh(f"dumpsys jobscheduler {PKG}"), "The look for alerts isn't planned."
    job = lambda n: sh(f"cmd jobscheduler run -f {PKG} {n}", check=False)
    owner.post("/api/pretend/heat", json={"drive": 2, "extra": 6}).raise_for_status()
    until("the server warns", 40, lambda: core.q("select * from alerts") and core.heat_stage == "warm")
    job(3)
    until("the phone shows it", 60, lambda: "warning level" in sh("dumpsys notification --noredact"))
    say("A warm drive shows up as an alert")
    warm = photo("warm.jpg", "red")
    job(1)
    time.sleep(8)
    assert not there("warm.jpg"), "It should wait while the drives are warm."
    owner.post("/api/pretend/heat", json={"drive": 2, "extra": 0}).raise_for_status()
    until("they cool down", 40, lambda: core.heat_stage == "ok")
    job(1)
    until("it goes on by itself", 60, lambda: same("warm.jpg", warm))
    say("Waits while the drives are warm")

    sh("cmd statusbar collapse", check=False)
    tap("Files", exact=True)
    tap("Photos")
    folder = there("one.jpg").parent
    tap(re.escape(folder.parent.name))
    tap(re.escape(folder.name))
    picture("6-files")
    tap("one.jpg")
    until("the photo shows", 20, lambda: find("Save", True))
    time.sleep(2)
    picture("7-photo")
    tap("Save", exact=True)
    until("it is saved on the phone", 40, lambda: adb("exec-out", "cat", "/sdcard/Download/one.jpg", check=False, raw=True) == first)
    sh("input keyevent 4")
    until("back closes the photo", 15, lambda: find("later.jpg") and not find("Save", True))
    say("Files open and can be saved")
    tap("Download", exact=True)
    saved = f"/sdcard/Download/{folder.name}.zip"
    def whole():
        names = sh(f"unzip -l {saved}", check=False)
        return "one.jpg" in names and "later.jpg" in names and adb("exec-out", "unzip", "-p", saved, f"{folder.name}/one.jpg", check=False, raw=True) == first
    until("a whole folder is saved on the phone", 180, whole)
    say("A whole folder can be saved, as a zip file")

    run.stop()
    sh(f"am force-stop {PKG}")
    run.start("other")
    sh(f"am start -W -n {PKG}/.MainActivity")
    until("another server is refused", 60, lambda: find("isn't reachable"))
    picture("8-unreachable")
    run.stop()
    run.start()
    tap("Try again")
    until("the right one is taken back", 150, lambda: find("All good"))
    say("Refuses a different server")

    did = owner.get("/api/devices").json()["devices"][0]["id"]
    owner.delete(f"/api/devices/{did}").raise_for_status()
    sh(f"am force-stop {PKG}")
    sh(f"am start -W -n {PKG}/.MainActivity")
    until("being removed is noticed", 60, lambda: find("was removed"))
    assert not re.search(r"JOB #\S+/[13]\b", sh(f"dumpsys jobscheduler {PKG}")), "Nothing may go on after the phone was removed."
    crash = sh("logcat -d -b crash | grep kuraboshi", check=False)
    assert not crash, crash
    updates()
    say("All good.")


if __name__ == "__main__":
    try:
        main()
    finally:
        for file in sorted(PICTURES.glob("*.png")):     # so they can be looked at from the job's log
            small, image = io.BytesIO(), Image.open(file).convert("RGB")
            image.thumbnail((420, 900))
            image.save(small, "JPEG", quality=62)
            print(f"PICTURE {file.stem} {base64.b64encode(small.getvalue()).decode()}")
        sys.stdout.flush()
        if sys.exc_info()[0]:
            import traceback
            traceback.print_exc()
            sys.stderr.flush()
            os._exit(1)
        os._exit(0)
