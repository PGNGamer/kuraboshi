"""Uses the Linux or Mac app on this computer the way a person does, against a running Kuraboshi server.

  desktop-test.py APP PICTURES SERVER NAME PASSWORD [OUTSIDE-ADDRESS]

SERVER is an address where ports 443 and 445 lead to the server; OUTSIDE-ADDRESS is a second
one that plays Tailscale. KURA_NEWER is a folder with a newer version, to try an update. Run as an ordinary account, for a throwaway PC only.
"""
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import websocket

APP, PICTURES, SERVER, NAME, PW = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), *sys.argv[3:6]
OUTSIDE = sys.argv[6] if len(sys.argv) > 6 else None
HOME = Path(os.environ["HOME"])
MAC = sys.platform == "darwin"
KEPT = HOME / ("Library/Application Support/Kuraboshi" if MAC else ".config/Kuraboshi")
SETTINGS, MINE = KEPT / "settings.json", Path("/Applications/Kuraboshi.app") if MAC else HOME / ".local/share/Kuraboshi/Kuraboshi.AppImage"
AUTOSTART = HOME / ("Library/LaunchAgents/com.nokaze.kuraboshi.plist" if MAC else ".config/autostart/kuraboshi.desktop")
WHAT, PC = ("mac", "Mac") if MAC else ("linux", "PC")
NEWER = os.environ.get("KURA_NEWER")
DRIVES = HOME / "Kuraboshi"
BASE = Path(f"/run/kuraboshi-drives/{os.getuid()}")
PICTURES.mkdir(parents=True, exist_ok=True)
started = time.time()


def say(text):
    print(f"[{time.time() - started:5.0f}s]   {WHAT.title()} app: {text}", flush=True)


class Window:
    """Looks into a page of the app, and presses what is on it."""

    def __init__(self, what):
        end = time.time() + 90
        while True:
            try:
                pages = json.load(urllib.request.build_opener(urllib.request.ProxyHandler({})).open("http://127.0.0.1:9333/json", timeout=5))
                url = next(p["webSocketDebuggerUrl"] for p in pages if p["type"] in ("page", "webview", "other") and what in p["url"])
                self.line = websocket.create_connection(url, timeout=60, suppress_origin=True, http_no_proxy=["127.0.0.1"])
                return
            except (OSError, StopIteration, ValueError, websocket.WebSocketException):
                assert time.time() < end, f"the app never showed {what}"
                time.sleep(0.5)

    def send(self, method, **params):
        self.n = getattr(self, "n", 0) + 1
        self.line.send(json.dumps({"id": self.n, "method": method, "params": params}))
        while True:
            got = json.loads(self.line.recv())
            if got.get("id") == self.n:
                assert "error" not in got, got
                return got["result"]

    def run(self, script):
        got = self.send("Runtime.evaluate", expression=script, awaitPromise=True, returnByValue=True, userGesture=True)
        assert "exceptionDetails" not in got, got
        return got["result"].get("value")

    def text(self):
        return self.run("document.body ? document.body.innerText : \"\"")

    def press(self, label, inside="document"):
        assert self.run(f"(() => {{ const b = [...{inside}.querySelectorAll('button')].find((x) => x.textContent === {json.dumps(label)} && !x.disabled && x.offsetParent); if (b) b.click(); return Boolean(b); }})()"), f"no button {label!r} in: {self.text()}"

    def until(self, what, seconds=60, no=None):
        end = time.time() + seconds
        while time.time() < end:
            text = self.text()
            if re.search(what, text) and not (no and re.search(no, text)):
                return text
            time.sleep(0.4)
        self.picture("stuck")
        raise AssertionError(f"never saw {what!r}, but:\n{text}\n{problems()}")

    def picture(self, name):
        (PICTURES / f"{WHAT}-{name}.png").write_bytes(base64.b64decode(self.send("Page.captureScreenshot")["data"]))


def problems():
    f = KEPT / "problems.txt"
    return f.read_text()[-3000:] if f.exists() else "no problems noted"


running = []


def start(file, *more):
    log = open(PICTURES / "app.log", "a")
    env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
    running.append(subprocess.Popen([str(file / "Contents/MacOS/Kuraboshi" if MAC else file), "--remote-debugging-port=9333", *more], env=env, stdout=log, stderr=log, start_new_session=True))


def stop():
    subprocess.run(["pkill", "-f", "/kuraboshi( |$).*--remote-debugging|remote-debugging-port=9333"])
    for p in running:
        p.wait(30)
    running.clear()
    time.sleep(1.5)


def mounted():
    out = {}
    if MAC:
        for line in subprocess.run(["/sbin/mount", "-t", "smbfs"], capture_output=True, text=True, check=True).stdout.splitlines():
            m = re.match(r"//[^@]*@([^/]+)/(\S+) on (.+) \(", line)
            if m and m[3].startswith(f"{DRIVES}/"):
                out[m[2]] = m[1]
        return out
    for line in open("/proc/self/mountinfo"):
        left, right = line.split(" - ", 1)
        if left.split(" ")[4].startswith(f"{BASE}/"):
            out[left.split(" ")[4].rsplit("/", 1)[1]] = right.split(" ")[1].strip("/").split("/")[0]
    return out


def linux_start():
    (HOME / ".config/gtk-3.0").mkdir(parents=True, exist_ok=True)
    (HOME / ".config/gtk-3.0/bookmarks").write_text("file:///tmp Temporary\n")
    places = HOME / ".local/share/user-places.xbel"
    places.parent.mkdir(parents=True, exist_ok=True)
    places.write_text('<?xml version="1.0"?>\n<xbel>\n <bookmark href="file:///tmp">\n  <title>Mine</title>\n </bookmark>\n</xbel>\n')
    start(APP)


def mac_start():
    """From where a download ends up. The app moves itself to Applications and starts again there."""
    shutil.rmtree(MINE, ignore_errors=True)
    subprocess.run(["open", str(APP)], check=True)
    end = time.time() + 120
    while subprocess.run(["pgrep", "-f", f"^{MINE}/Contents/MacOS/Kuraboshi"], capture_output=True).returncode:
        assert time.time() < end, ("the app didn't move to Applications", problems())
        time.sleep(0.5)
    time.sleep(3)
    subprocess.run(["codesign", "--verify", "--deep", "--strict", str(MINE)], check=True)
    subprocess.run(["pkill", "-f", f"^{MINE}/Contents/MacOS/Kuraboshi"])
    time.sleep(2)
    start(MINE)


def main():
    places = HOME / ".local/share/user-places.xbel"
    (mac_start if MAC else linux_start)()
    w = Window("page.html")
    w.until("Connect to Kuraboshi")
    w.picture("connect")
    assert MAC or MINE.exists() and os.access(MINE, os.X_OK) and (HOME / ".local/share/applications/kuraboshi.desktop").exists()
    fill = lambda **f: w.run("".join(f"(() => {{ const i = document.getElementById({json.dumps(k)}); i.value = {json.dumps(v)}; i.dispatchEvent(new Event('input')); }})();" for k, v in f.items()))
    fill(host=SERVER, name=NAME, password="not the password")
    w.press("Connect")
    w.until("Wrong name or password")
    fill(password=PW)
    w.press("Connect")
    w.until("Connected at home", 40)
    assert PW not in SETTINGS.read_text() and SETTINGS.stat().st_mode & 0o077 == 0
    end = time.time() + 60
    while not AUTOSTART.exists():
        assert time.time() < end, "it doesn't start by itself"
        time.sleep(0.5)
    if MAC:
        subprocess.run(["plutil", "-lint", str(AUTOSTART)], check=True)
    else:
        w.until("One step to turn on network drives")
        w.picture("setup")
        w.press("Set up network drives")
    w.until("View and edit, connected", 90, no="One step")
    w.picture("drives")
    say("connected, with its drives" + ("" if MAC else ", after an administrator's permission"))

    view = [d["name"] for d in json.loads(w.run("JSON.stringify(S.list)")) if not d["edit"]]
    first = next(d for d in json.loads(w.run("JSON.stringify(S.list)")) if d["edit"])
    at, key = DRIVES / first["folder"], first["key"]
    if mounted():
        (at / "from here").mkdir(exist_ok=True)
        data = os.urandom(40_000_000)
        began = time.time()
        (at / "from here/Größe & co.bin").write_bytes(data)
        os.sync()
        fast = 40 / (time.time() - began)
        assert (at / "from here/Größe & co.bin").read_bytes() == data
        st = (at / "from here/Größe & co.bin").stat()
        assert st.st_uid == os.getuid() and (MAC and DRIVES.stat().st_mode & 0o077 == 0 or st.st_mode & 0o077 == 0), st
        shutil.copy("/usr/bin/true", at / "from here/true")
        for name in view:
            try:
                (DRIVES / name / "no.txt").write_text("x")
                raise AssertionError("wrote to a drive that is view only")
            except (OSError if MAC else PermissionError):
                pass
        # Nobody else on this PC gets in, or gets the service to do anything.
        other = subprocess.run(["sudo", "-u", "nobody", "ls", str(at)], capture_output=True, text=True) if MAC else subprocess.run(["sudo", "-u", "nobody", "sh", "-c", f"ls '{BASE}/{key}'; echo '{{\"do\": \"list\"}}' | python3 -c \"import socket,sys; s=socket.socket(socket.AF_UNIX); s.connect('/run/kuraboshi-drives.sock'); s.sendall(sys.stdin.buffer.read()); print(s.recv(500))\""], capture_output=True, text=True)
        assert "denied" in other.stderr and (MAC or "EPERM" in other.stdout), other
        say(f"files go to the drive and back at about {fast:.0f} MB a second, and nobody else on the {PC} gets in")
    elif MAC:
        raise AssertionError("no drive is really connected")
    marks = "" if MAC else (HOME / ".config/gtk-3.0/bookmarks").read_text()
    assert MAC or marks == f"file:///tmp Temporary\nfile://{DRIVES} Kuraboshi\n" and places.read_text().count("<bookmark href") == 2, marks

    w.press("Server panel")
    panel = Window(f"https://{SERVER}/")
    panel.until("Files|Overview|Drives", 60)
    assert NAME in panel.text() or panel.run("fetch('/api/state').then((r) => r.json()).then((s) => s.me.name)") == NAME
    panel.picture("panel")
    assert panel.run("typeof require + typeof process") == "undefinedundefined"
    w.press("Away from home")
    w.until("On this " + PC + ": (Tailscale isn't installed|Tailscale is|sign in|ready)", 30)
    w.picture("away")
    w.press("Settings")
    w.until("You have version")
    w.picture("settings")
    w.press("Network drives")
    say("the server panel opens signed in")

    w.run(f"document.querySelector('[aria-label=\"Connect {first['name']}\"]').click()")
    w.until("turned off")
    assert key not in mounted()
    w.run(f"document.querySelector('[aria-label=\"Connect {first['name']}\"]').click()")
    w.until("View and edit, connected")
    if OUTSIDE and mounted():
        # Started while out, and then home again. A program that has a file open keeps its drive.
        stop()
        s = json.loads(SETTINGS.read_text())
        SETTINGS.write_text(json.dumps({**s, "host": OUTSIDE, "homeIp": None, "awayIp": OUTSIDE}))
        start(MINE)
        w = Window("page.html")
        w.until("Connected from outside", 60)
        w.until("View and edit, connected", 200)
        assert mounted()[key] == OUTSIDE, mounted()
        stop()
        s = json.loads(SETTINGS.read_text())
        SETTINGS.write_text(json.dumps({**s, "host": SERVER, "homeIp": SERVER}))
        held = open(at / "from here/held.txt", "w")
        held.write("still writing")
        held.flush()
        Path("/tmp/kura-open").touch()
        start(MINE, "--tray")
        w = Window("page.html")
        w.until("Connected at home", 60)
        w.until("still goes through Tailscale", 60)
        assert mounted()[key] == OUTSIDE
        held.write(", and done")
        held.close()
        Path("/tmp/kura-open").unlink()
        w.run("window.kura.ask('again')")
        end = time.time() + 90
        while mounted().get(key) != SERVER:
            assert time.time() < end, (mounted(), w.text())
            time.sleep(1)
        assert (at / "from here/held.txt").read_text() == "still writing, and done"
        say("the drives move between home and outside, and wait for an open file")

    w.press("Settings")
    w.press("Look for a new version")
    w.until("the newest|couldn't be reached|There is no|is ready", 40)
    w.press("Disconnect this " + PC)
    w.press("Yes, disconnect it")
    w.until("Connect to Kuraboshi", 40)
    assert not mounted() and not DRIVES.exists() and not AUTOSTART.exists() and '"key": null' in SETTINGS.read_text()
    assert MAC or (HOME / ".config/gtk-3.0/bookmarks").read_text() == "file:///tmp Temporary\n" and places.read_text().count("<bookmark href") == 1
    stop()
    assert "no problems" in problems(), problems()
    say("disconnects and leaves nothing behind")
    if NEWER:
        # A new version, from a stand-in for GitHub
        site = subprocess.Popen([sys.executable, "-m", "http.server", "9444", "--bind", "127.0.0.1", "-d", NEWER], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            os.environ["KURABOSHI_UPDATES"] = "http://127.0.0.1:9444/"
            start(MINE)
            w = Window("page.html")
            w.until("Connect to Kuraboshi")
            w.run("window.kura.ask('look')")
            end = time.time() + 60
            while not w.run("S.update.ready || ''"):
                assert time.time() < end, ("no update was found", w.run("S.update.text"))
                time.sleep(0.5)
            w.run("window.kura.ask('install') && 1")
            now = lambda: subprocess.run(["defaults", "read", f"{MINE}/Contents/Info", "CFBundleShortVersionString"], capture_output=True, text=True).stdout.strip() if MAC else (MINE.parent / "version").read_text().strip()
            end, said = time.time() + 300, ""
            while now() != "9.9.9" or subprocess.run(["pgrep", "-f", f"^{MINE}/Contents/MacOS/Kuraboshi" if MAC else "/kuraboshi( |$)"], capture_output=True).returncode:
                try:
                    said = w.run("S.update.text")
                except Exception:       # it closed, to start again as the new one
                    pass
                assert time.time() < end, ("the update didn't go in", now(), said, problems())
                time.sleep(1)
            time.sleep(3)
            if MAC:
                subprocess.run(["codesign", "--verify", "--deep", "--strict", str(MINE)], check=True)
                assert not [p for p in MINE.parent.iterdir() if p.name.startswith(".Kuraboshi")]
            say("updates itself and starts again")
        finally:
            site.kill()
            subprocess.run(["pkill", "-f", f"^{MINE}/Contents" if MAC else "/kuraboshi( |$)"])


try:
    main()
except BaseException:
    print(problems(), (PICTURES / "app.log").read_text()[-2000:] if (PICTURES / "app.log").exists() else "", flush=True)
    raise
finally:
    subprocess.run(["pkill", "-f", "remote-debugging-port=9333"])
