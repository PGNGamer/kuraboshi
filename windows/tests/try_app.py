"""Installs the app on this Windows PC and uses it against a real Kuraboshi server
with real Windows network drives. For a throwaway PC only: it makes Windows
accounts and shares. Run as administrator:  python try_app.py SETUP.exe PICTURES

127.0.0.1 plays the home address, and this PC's own network address the way in
from outside.
"""
import contextlib
import ctypes
import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[2]))
import uvicorn  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from pywinauto import Desktop  # noqa: E402

from kuraboshi.api import create_app  # noqa: E402
from kuraboshi.system import LinuxSystem  # noqa: E402

SETUP, PICTURES = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
WORK = Path(os.environ["RUNNER_TEMP"]) / f"try-{os.getpid()}"
OUTSIDE = next(a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET) if not a[4][0].startswith("127."))
PW = "correct horse battery"
PICTURES.mkdir(parents=True, exist_ok=True)
(WORK / "pool").mkdir(parents=True)
started = time.time()


def say(text):
    print(f"[{time.time() - started:4.0f}s] {text}", flush=True)


def ps(script):
    done = subprocess.run(["powershell", "-NoProfile", "-Command", "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; " + script], capture_output=True, text=True,
                          env={k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"})      # the newer PowerShell's own list confuses this one
    if done.returncode:
        raise RuntimeError(done.stderr)
    return done.stdout


class WindowsShares:
    """Stands in for the server's helper: Windows does the sharing instead of Samba."""

    def __init__(self):
        self.on, self.plan, self.open = "on", None, {}

    def __call__(self, *args, stdin=None):
        if args[0] == "pool":
            return {"state": "ready", "health": "ONLINE", "members": [], "note": ""}
        if args[0] == "disks":
            return []
        if args[0] == "remote":
            return {"drives": {"state": self.on}, "away": {"state": "on", "ip": OUTSIDE, "name": "kuraboshi.example.ts.net", "online": True}}
        if args[0] == "open-files":
            return {"files": self.open}
        if args[0] == "shares":
            self.plan = plan = json.loads(stdin)
            s = "Get-LocalUser | ? Name -like 'kd*' | ? { @(" + ",".join(f"'{u}'" for u in plan["users"]) + ") -notcontains $_.Name } | Remove-LocalUser; "
            for user, pw in plan["passwords"].items():
                s += f"$p = ConvertTo-SecureString '{pw}' -AsPlainText -Force; if (Get-LocalUser {user} -EA 0) {{ Set-LocalUser {user} -Password $p }} else {{ New-LocalUser {user} -Password $p | Out-Null }}; "
            for share in plan["shares"]:
                k, path = share["key"], WORK / "pool" / "drives" / share["key"]
                s += f"if (Get-SmbShare {k} -EA 0) {{ Remove-SmbShare {k} -Force }}; "
                if share["view"] or share["edit"]:
                    s += f"icacls '{path}' /grant '*S-1-1-0:(OI)(CI)M' /q | Out-Null; New-SmbShare {k} -Path '{path}' -EncryptData $true"
                    s += (" -ReadAccess " + ",".join(share["view"]) if share["view"] else "") + (" -ChangeAccess " + ",".join(share["edit"]) if share["edit"] else "") + " | Out-Null; "
            ps(s)
        return {"ok": True}


@contextlib.contextmanager
def looking_into(folder):
    """Hold a folder the way File Explorer does."""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = ctypes.c_void_p
    k.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    held = k.CreateFileW(folder, 1, 7, None, 3, 0x02000000, None)
    assert held and held != ctypes.c_void_p(-1).value, ctypes.get_last_error()
    try:
        yield
    finally:
        k.CloseHandle(ctypes.c_void_p(held))


def certificate(name):
    key, cert = WORK / f"{name}.key", WORK / f"{name}.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "30", "-subj", "/CN=kuraboshi.local",
                    "-addext", "subjectAltName=DNS:kuraboshi.local", "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True, env={**os.environ, "MSYS_NO_PATHCONV": "1"})
    return str(key), str(cert)


class Address:
    """The server, at one address, that can be unplugged and plugged back in."""

    def __init__(self, app, ip):
        self.app, self.ip = app, ip

    def start(self, cert):
        self.server = uvicorn.Server(uvicorn.Config(self.app, host=self.ip, port=443, ssl_keyfile=cert[0], ssl_certfile=cert[1], log_level="warning", timeout_graceful_shutdown=1))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        while not self.server.started:
            time.sleep(0.1)

    def stop(self):
        self.server.should_exit = True
        self.thread.join(20)


def until(what, seconds, check):
    end, problem = time.time() + seconds, None
    while time.time() < end:
        try:
            got = check()
            if got:
                return got
        except Exception as exc:  # the window is still changing
            problem = exc
        time.sleep(0.7)
    picture("stuck")
    print("windows:", [(w.window_text(), w.class_name()) for w in Desktop(backend="uia").windows()])
    print(subprocess.run(["tasklist", "/fi", "imagename eq Kuraboshi.exe"], capture_output=True, text=True).stdout)
    print(ps("Get-WinEvent -FilterHashtable @{LogName='Application'; StartTime=(Get-Date).AddMinutes(-15)} -EA 0 | ? Message -match 'Kuraboshi' | select -First 3 -Expand Message"))
    raise SystemExit(f"FAILED: {what} ({problem!r})")


def window():
    return Desktop(backend="uia").window(title="Kuraboshi", class_name="Window")


def find(**how):
    return window().child_window(**how).wrapper_object()


def text(id_):
    return find(auto_id=id_).window_text()


def picture(name):
    from PIL import ImageGrab
    try:
        window().set_focus()
    except Exception:
        pass
    time.sleep(1.2)
    ImageGrab.grab().save(PICTURES / f"{name}.png")


def stuck():
    if text("WebTitle") == "The panel didn't open":
        raise SystemExit("FAILED: the panel says: " + text("WebText"))


def press(title, kind="Button"):
    find(title=title, control_type=kind).click_input()


def target(letter):
    out = subprocess.run(["net", "use", letter + ":"], capture_output=True, text=True).stdout
    return next((line.split()[-1] for line in out.splitlines() if "\\\\" in line), None)


def main():
    helper = WindowsShares()
    system = LinuxSystem(helper, WORK / "pool")
    system.ready = lambda: True
    app = create_app(WORK / "data", system, watch_heat=False)
    owner = TestClient(app, headers={"X-Kuraboshi": "1"})
    app.state.core.setup_code = "ABCD-EFGH"
    owner.post("/api/setup", json={"name": "Olive", "password": PW, "code": "ABCD-EFGH"}).raise_for_status()
    app.state.core.prepare_storage()
    code = owner.post("/api/users", json={"name": "Sam", "level": "member", "access": {"photos": 1, "nokaze": 2}, "away": True}).json()["code"]
    TestClient(app, headers={"X-Kuraboshi": "1"}).post("/api/claim", json={"name": "Sam", "code": code, "password": PW}).raise_for_status()
    drives = WORK / "pool" / "drives"
    (drives / "photos" / "holiday.jpg").write_bytes(b"picture")
    good, other = certificate("good"), certificate("other")
    home, away = Address(app, "127.0.0.1"), Address(app, OUTSIDE)
    home.start(good)
    away.start(good)
    say("Server running")

    # The test PC's own path has a WebView2 loader somewhere, which hid that ours was the wrong one. A normal PC has none.
    windows = os.environ["SystemRoot"]
    os.environ["PATH"] = ";".join([windows + "\\System32", windows, windows + "\\System32\\WindowsPowerShell\\v1.0"])
    subprocess.run([str(SETUP), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", f"/LOG={PICTURES / 'setup.log'}"], check=True, timeout=180)
    here = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Kuraboshi"
    print("loaders:", [str(p.relative_to(here)) for p in here.rglob("WebView2Loader.dll")])
    until("the app opens after installing", 60, lambda: window().exists())
    say("Installed")
    picture("1-connect")
    find(auto_id="Host").set_edit_text("127.0.0.1")
    find(auto_id="UserName").set_edit_text("Sam")
    find(auto_id="Password").type_keys("wrong{SPACE}password", with_spaces=True)
    press("Connect")
    until("a wrong password is explained", 30, lambda: "password" in text("ConnectProblem").lower())
    picture("2-wrong-password")
    find(auto_id="Password").type_keys("^a" + PW, with_spaces=True)
    press("Connect")
    until("the edit drive connects", 90, lambda: text("Status-nokaze") == "View and edit, connected")
    until("the view drive connects", 30, lambda: text("Status-photos") == "View only, connected")
    assert text("LinkText") == "Connected at home"
    picture("3-drives")
    saved = until("the settings are saved", 10, lambda: (Path(os.environ["LOCALAPPDATA"]) / "Kuraboshi" / "settings.json").read_text())
    letter = {d["Key"]: d["Letter"] for d in json.loads(saved)["Drives"]}
    assert len(letter) == 2, letter
    assert PW not in saved and "token" not in saved.lower()
    n, p = letter["nokaze"], letter["photos"]
    Path(f"{n}:/case.txt").write_text("v1")
    assert (drives / "nokaze" / "case.txt").read_text() == "v1" and Path(f"{p}:/holiday.jpg").read_bytes() == b"picture"
    try:
        Path(f"{p}:/no.txt").write_text("no")
        raise SystemExit("FAILED: a view-only drive could be written to")
    except PermissionError:
        pass
    say(f"Drives {n}: and {p}: work, and view only means view only")

    press("Server panel", "RadioButton")
    until("the panel shows inside the app", 90, lambda: window().child_window(title="Trash bin", control_type="Button").exists() or window().child_window(title_re="Trash bin.*").exists() or stuck())
    picture("4-panel")
    say("The server panel is signed in, inside the app")

    press("Away from home", "RadioButton")
    until("the server side is ready", 20, lambda: "kuraboshi.example.ts.net" in text("AwayServerText"))
    press("Check the connection")
    until("the outside check works", 30, lambda: text("AwayTestText").startswith("It works"))
    picture("5-away")
    press("Settings", "RadioButton")
    until("settings show the account", 10, lambda: "Sam" in text("AccountText"))
    assert find(auto_id="StartUp").get_toggle_state() == 1
    picture("6-settings")

    press("Network drives", "RadioButton")
    find(title="Letter for Photos", control_type="ComboBox").click_input()
    time.sleep(2)
    picture("6b-letters")
    print("letters:", [i.window_text() for i in find(title="Letter for Photos", control_type="ComboBox").descendants(control_type="ListItem")])
    from pywinauto.keyboard import send_keys
    send_keys("{END}{ENTER}")
    until("the drive moves to another letter", 60, lambda: target("Z") and not target(p) and text("Status-photos") == "View only, connected")
    for _ in range(4):          # a window that pops up on the test PC can swallow a click
        window().set_focus()
        find(title="Connect Photos", control_type="CheckBox").click_input()
        time.sleep(4)
        if not find(title="Connect Photos", control_type="CheckBox").get_toggle_state():
            break
    until("the drive turns off", 60, lambda: not target("Z") and text("Status-photos").endswith("turned off"))
    say("Letters and switches work")

    # A copy that is running must never be cut off, even when the server is too busy to answer.
    with open(f"{n}:/big-copy.bin", "wb", buffering=0) as copy:
        copy.write(b"x" * 1_000_000)
        home.stop()
        end = time.time() + 100
        while time.time() < end:
            copy.write(b"x" * 1_000_000)
            assert target(n) == f"\\\\127.0.0.1\\nokaze", target(n)
            time.sleep(1)
        written = copy.tell()
    assert (drives / "nokaze" / "big-copy.bin").stat().st_size == written
    say("A copy keeps going while the server doesn't answer the app")
    until("it goes on from outside", 90, lambda: text("LinkText") == "Connected from outside" and (target(n) or "").startswith("\\\\" + OUTSIDE))
    until("the drive says so", 60, lambda: text("Status-nokaze") == "View and edit, connected")
    Path(f"{n}:/away.txt").write_text("from outside")
    assert (drives / "nokaze" / "away.txt").read_text() == "from outside"
    picture("7-from-outside")
    # A folder that is open in a window, and then a file, while the server is found at home again
    helper.open = {"nokaze": 1}
    with looking_into(f"{n}:\\"):
        home.start(good)
        until("it says the drive is still on the slow way", 90, lambda: text("LinkText") == "Connected at home" and window().child_window(title_re="This drive still goes through Tailscale.*").exists())
        picture("7b-still-tailscale")
        time.sleep(40)
        assert target(n).startswith("\\\\" + OUTSIDE), "It took the drive away while a file was open."
        helper.open = {}
        until("it comes home although a folder is open", 90, lambda: (target(n) or "").startswith("\\\\127.0.0.1"))
    until("nothing is left to say", 60, lambda: text("Status-nokaze") == "View and edit, connected" and not window().child_window(title_re="This drive still goes through Tailscale.*").exists())
    assert Path(f"{n}:/away.txt").read_text() == "from outside"
    say("Switches between home and outside by itself, and a folder window doesn't keep a drive on the slow way")

    home.stop(); away.stop(); home.start(other); away.start(other)
    until("another server is refused", 90, lambda: text("LinkText") == "Different server")
    picture("8-different-server")
    home.stop(); away.stop()
    until("no server is noticed", 90, lambda: text("LinkText") == "Not connected")
    home.start(good); away.start(good)
    until("it recovers", 90, lambda: text("LinkText") == "Connected at home")
    say("Refuses a different server, and recovers after an outage")

    window().close()
    time.sleep(2)
    assert target(n), "closing the window must not drop the drives"
    exe = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Kuraboshi" / "Kuraboshi.exe"
    subprocess.run([str(exe)], timeout=20)
    until("starting it again shows the window", 20, lambda: window().is_visible())
    say("Lives in the tray")

    apps = system.apps = WORK / "apps"
    press("Settings", "RadioButton")
    press("Look for a new version")
    until("the server has no apps yet", 40, lambda: "doesn't have that app yet" in text("UpdateText"))
    apps.mkdir()
    (apps / SETUP.name).write_bytes(SETUP.read_bytes())
    def offer(version, digest=hashlib.sha256(SETUP.read_bytes()).hexdigest()):
        (apps / "windows.json").write_text(json.dumps({"version": version, "file": SETUP.name, "sha256": digest}))
    offer("1.0.0")
    press("Look for a new version")
    until("there is nothing new", 40, lambda: text("UpdateText").endswith("the newest."))
    offer("9.9.9", "0" * 64)
    press("Look for a new version")
    until("the new version is found", 40, lambda: "9.9.9 is ready" in text("UpdateText"))
    picture("8-update")
    press("Install version 9.9.9")
    until("a damaged one is refused", 60, lambda: "damaged" in text("UpdateText"))
    say("Refuses a damaged new version")
    offer("9.9.9")
    was = window().process_id()
    press("Install version 9.9.9")
    until("the new one opens by itself", 180, lambda: window().process_id() != was)
    until("it is still connected after an update", 90, lambda: text("LinkText") == "Connected at home" and text("Status-nokaze") == "View and edit, connected")
    say("Gets its new version from the server, and stays connected")

    did = [d for d in owner.get("/api/devices").json()["devices"] if d["owner"] == "Sam"][0]["id"]
    owner.delete(f"/api/devices/{did}").raise_for_status()
    until("being removed is noticed", 90, lambda: text("LinkText") == "This PC was removed" and not target(n))
    picture("9-removed")
    press("Disconnect this PC")
    until("it can be connected again", 30, lambda: find(auto_id="Host"))
    find(auto_id="Host").set_edit_text("https://127.0.0.1/")
    find(auto_id="UserName").set_edit_text("Olive")
    find(auto_id="Password").type_keys(PW, with_spaces=True)
    press("Connect")
    until("the owner gets all four", 120, lambda: all(text(f"Status-{k}") == "View and edit, connected" for k in ("plex", "photos", "games", "nokaze")))
    picture("10-owner")
    helper.on = "off"
    app.state.core.system._cache.clear()
    until("turning drives off on the server is explained", 60, lambda: "turned off on the server" in text("TroubleText"))
    helper.on = "on"
    app.state.core.system._cache.clear()        # the server's own regular look does this
    until("and they come back", 60, lambda: text("Status-plex") == "View and edit, connected")
    say("Removing, reconnecting and turning off all work")

    # Microsoft's WebView2 can be broken on a PC: here its 64-bit part is replaced with the 32-bit one
    def restart():
        subprocess.run(["taskkill", "/f", "/im", "Kuraboshi.exe"], capture_output=True)
        subprocess.run(["taskkill", "/f", "/im", "msedgewebview2.exe"], capture_output=True)
        time.sleep(3)
        subprocess.Popen([str(exe)])
        until("the app opens again", 60, lambda: window().exists() and text("LinkText") == "Connected at home")
        press("Server panel", "RadioButton")
    root = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft" / "EdgeWebView" / "Application"
    newest = max((d for d in root.iterdir() if d.name[0].isdigit()), key=lambda d: [int(x) for x in d.name.split(".")])
    subprocess.run(["taskkill", "/f", "/im", "Kuraboshi.exe"], capture_output=True)
    subprocess.run(["taskkill", "/f", "/im", "msedgewebview2.exe"], capture_output=True)
    time.sleep(3)
    part = newest / "EBWebView" / "x64" / "EmbeddedBrowserWebView.dll"
    good_part = part.read_bytes()
    part.write_bytes((newest / "EBWebView" / "x86" / "EmbeddedBrowserWebView.dll").read_bytes())
    restart()
    broken = until("a broken WebView2 is explained", 60, lambda: "WebView2 on this PC" in text("WebText").replace("the one on", "WebView2 on") and text("WebText") or ("format" in text("WebText") and text("WebText")))
    print("it says:", broken)
    picture("11-broken")
    if "incorrect format" not in broken:
        import shutil
        # Made complete under another name first, since the app keeps looking in the meantime
        older, making = root / ("99." + newest.name.split(".", 1)[1]), root / "making"
        shutil.copytree(newest, making)
        (making / "EBWebView" / "x64" / "EmbeddedBrowserWebView.dll").write_bytes(good_part)
        making.rename(older)
        restart()
        until("the one before it is used instead", 90, lambda: window().child_window(title_re="Trash bin.*").exists())
        say("A broken WebView2 is explained, and an older one that works is used")
    part.write_bytes(good_part)

    remove = next((exe.parent).glob("unins*.exe"))
    subprocess.run([str(remove), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], check=True, timeout=180)
    until("removing the app takes everything along", 60, lambda: not exe.exists() and not any(target(c) for c in "KLMNOPQRSTUVWXYZ") and owner.get("/api/devices").json()["devices"] == [])
    run = ps("(Get-ItemProperty HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run).Kuraboshi").strip()
    assert run == "", run
    say("Uninstalls cleanly. All good.")


if __name__ == "__main__":
    try:
        main()
    finally:
        log = Path(os.environ["LOCALAPPDATA"]) / "Kuraboshi" / "problems.txt"
        if log.exists():
            print("---- problems.txt ----\n" + log.read_text())
        if os.environ.get("SHOW_PICTURES"):       # so they can be looked at from the job's log
            import base64
            import io
            from PIL import Image
            for file in sorted(PICTURES.glob("*.png")):
                small = io.BytesIO()
                image = Image.open(file).convert("RGB")
                image.thumbnail((1100, 900))
                image.save(small, "JPEG", quality=62)
                print(f"PICTURE {file.stem} {base64.b64encode(small.getvalue()).decode()}")
        sys.stdout.flush()
