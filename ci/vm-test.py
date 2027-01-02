#!/usr/bin/python3
"""Installs a finished image in a virtual PC and uses it, before it is released.

  python3 ci/vm-test.py kuraboshi-X-installer.iso WORK-FOLDER

Install from the stick, start from the drive, make the owner and the storage,
save a file, update to a newer version, recover from a broken one, and check
the file is still there. Also: network drives, and the private connection
from outside as far as its sign-in link. Needs: qemu-system-x86, xorriso, python3-pexpect, smbclient.
"""
import base64
import functools
import hashlib
import http.cookiejar
import http.server
import io
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

import pexpect

ISO, WORK = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2])
CODE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAST = os.access("/dev/kvm", os.R_OK | os.W_OK)
BIG = os.environ.get("BIG") == "1" or os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") > 13e9      # room for games in it
SLOW = 1 if FAST else 4          # without hardware help everything takes longer
PW, ADMIN = "correct horse battery", "practice pass 1"
os.makedirs(WORK, exist_ok=True)
os.chdir(WORK)
started = time.time()


def say(text):
    print(f"[{time.time() - started:5.0f}s] {text}", flush=True)


def machine(*extra, log, fast=True):
    drives = ["-drive", "file=fast.qcow2,if=none,id=f", "-device", "nvme,drive=f,serial=FASTTEST1"] if fast else []
    for i in range(1, 5):
        drives += ["-drive", f"file=sas{i}.qcow2,if=none,id=s{i}", "-device", f"scsi-hd,drive=s{i},serial=SASTEST000{i},wwn=0x5000c5000000000{i}" + (",write-cache=off" if i < 3 else "")]     # as server drives often come
    args = [*(["-accel", "kvm", "-cpu", "host"] if FAST else ["-accel", "tcg,thread=multi", "-cpu", "max"]), "-smp", "2", "-m", "8192" if BIG else "3072",
            # The old BIOS can't start from NVMe with this much memory, so it starts the new way (UEFI)
            *(["-bios", "/usr/share/ovmf/OVMF.fd"] if BIG else []), "-display", "none",
            "-drive", "file=boot.qcow2,if=none,id=b", "-device", "nvme,drive=b,serial=NVMETEST1,bootindex=1", "-device", "virtio-scsi-pci", *drives,
            "-nic", "user,model=e1000e,hostfwd=tcp:127.0.0.1:18443-:443,hostfwd=tcp:127.0.0.1:18445-:445", "-serial", "stdio", "-monitor", f"unix:{WORK}/monitor,server,nowait", *extra]
    vm = pexpect.spawn("qemu-system-x86_64", args, encoding="utf-8", codec_errors="replace", timeout=150 * SLOW)
    vm.logfile_read = open(log, "w")
    return vm


class Page:
    """Talks to Kuraboshi the way the web page does."""

    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.open = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(self.jar),
                                                urllib.request.HTTPSHandler(context=ssl._create_unverified_context())).open

    def __call__(self, method, path, body=None, raw=None, timeout=200, key=None):
        data = raw if raw is not None else json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request("https://127.0.0.1:18443" + path, method=method, data=data, headers={"X-Kuraboshi": "1", "Content-Type": "application/json",
                                                  **({"Authorization": "Bearer " + key} if key else {})})
        with self.open(request, timeout=timeout) as answer:
            got = answer.read()
        return got if "download" in path or path.startswith("/api/apps/") else json.loads(got)

    def wait(self, seconds=150):
        until = time.time() + seconds * SLOW
        while time.time() < until:
            try:
                return self("GET", "/api/state", timeout=8)
            except (OSError, ValueError):
                time.sleep(2)
        raise SystemExit("Kuraboshi never answered.")


def package(version, broken=False):
    subprocess.run([f"{CODE}/installer/package.sh", version, "site"], check=True)
    if broken:       # a program that stops the moment it starts
        name = f"site/kuraboshi-{version}.tar.gz"
        with tarfile.open(name) as tar:
            tar.extractall("broken", filter="data")
        open("broken/kuraboshi/__main__.py", "w").write("raise SystemExit('broken on purpose')\n")
        subprocess.run(["tar", "-C", "broken", "-czf", name, "kuraboshi", "system"], check=True)
        info = json.load(open("site/update.json"))
        info["sha256"] = subprocess.check_output(["sha256sum", name], text=True).split()[0]
        json.dump(info, open("site/update.json", "w"))


def update(page, action):
    before = page("GET", "/api/updates")["at"]
    page("POST", "/api/updates", {"action": action})
    until = time.time() + 300 * SLOW
    while time.time() < until:
        time.sleep(3)
        try:
            now = page("GET", "/api/updates", timeout=20)
        except (OSError, ValueError):
            continue
        if not now["busy"] and now["at"] != before:
            say(f"  {now['result']}")
            return now
    raise SystemExit("The update never finished.")


def speed(page, shell):
    """The drives' write caches, a big upload that is cut off, and the check that says why it is slow."""
    caches = re.findall(r"write \w+", shell("cat /sys/block/sd*/device/scsi_disk/*/cache_type").split("cache_type", 1)[1])
    assert caches == ["write back"] * 4, caches
    big, where = os.urandom(48 << 20) * 8, "/api/files/part?drive=nokaze&path=big.bin&stamp=1&total=" + str(8 * (48 << 20))
    waits, going = [], True

    def ask():      # what the Windows app does all the time: a slow answer used to cost it the drive
        while going:
            t = time.time()
            page("GET", "/api/state")
            waits.append(time.time() - t)
            time.sleep(0.5)
    asker = threading.Thread(target=ask)
    asker.start()
    try:
        cut = ssl._create_unverified_context().wrap_socket(socket.create_connection(("127.0.0.1", 18443)))
        cookie = "; ".join(f"{c.name}={c.value}" for c in page.jar)
        cut.sendall(f"PUT {where}&at=0 HTTP/1.1\r\nHost: kuraboshi\r\nX-Kuraboshi: 1\r\nCookie: {cookie}\r\nContent-Length: {len(big)}\r\n\r\n".encode() + big[:100 << 20])
        cut.close()
        time.sleep(4 * SLOW)
        have = page("GET", where)["have"]
        assert 0 < have <= 100 << 20, have
        done = page("PUT", f"{where}&at={have}", raw=big[have:])
        assert done["done"], done
    finally:
        going = False
        asker.join()
    assert hashlib.sha256(big).hexdigest() in shell("sha256sum /srv/kura/drives/nokaze/big.bin")
    assert max(waits) < 5 * SLOW, f"The server took {max(waits):.1f} seconds to answer during an upload."
    shell("rm /srv/kura/drives/nokaze/big.bin")
    say(f"An upload that was cut off at {have >> 20} MB went on. Slowest answer meanwhile: {max(waits):.2f} seconds")
    page("POST", "/api/check")
    time.sleep(3)
    result = wait_for("the speed check", 400, lambda: (d := page("GET", "/api/check"))["state"] == "done" and d)
    assert "error" not in result and len(result["drives"]) == 4 and all(d["read"] and d["cache"] == "write back" for d in result["drives"].values()), result
    assert result["writes"]["kura"] and result["network"]["speed"] and ".kura-check" not in shell("ls -A /srv/kura")[20:], result
    say("The speed check says: " + " | ".join(w["text"] for w in result["words"]))


def system_page(page):
    """The specs, read from a running system: a virtual PC has few sensors, but all of the parts."""
    page("GET", "/api/specs")
    time.sleep(2)
    s = page("GET", "/api/specs")
    assert s["cpu"]["name"] != "Unknown processor" and s["cpu"]["threads"] and s["load"] is not None, s
    assert sum(m["size"] for m in s["memory"]) > 1 << 30, "The helper has to read the memory modules: " + str(s["memory"])
    assert any(n["up"] and n["name"] for n in s["network"]) and s["controllers"] and "24.04" in s["system"] and s["memory_use"]["used"] > 0, s
    assert len(s["drives"]) >= 4 and any(d["temp"] for d in s["drives"]) and s["uptime"] > 1, s
    say(f"The System page knows its parts: {s['cpu']['name']}, {len(s['memory'])} memory module(s), {s['controllers'][0]}, {s['network'][0]['name']}")


def phones(page):
    """What the phone apps ask for: a photo backed up once, shown again, and alerts."""
    key = page("POST", "/api/devices/pair", {"name": "Olive", "password": PW, "device": "Pixel"})["token"]
    picture, taken = os.urandom(200_000), time.time() - 86400
    ask = {"phone": "Pixel", "items": [{"name": "IMG_1.jpg", "size": len(picture), "taken": taken}]}
    path = page("POST", "/api/photos/plan", ask, key=key)["paths"][0]
    q = urllib.parse.urlencode({"drive": "photos", "path": path, "total": len(picture), "stamp": "1"})
    assert page("GET", "/api/files/part?" + q, key=key)["have"] == 0
    assert page("PUT", f"/api/files/part?{q}&at=0", raw=picture, key=key)["done"]
    page("POST", "/api/photos/done", {**ask["items"][0], "path": path}, key=key)
    assert page("POST", "/api/photos/plan", ask, key=key)["paths"] == [None]
    assert page("GET", "/api/photos")["latest"] == [path]
    assert page("GET", "/api/files/download?" + urllib.parse.urlencode({"drive": "photos", "path": path})) == picture
    with page.open("https://127.0.0.1:18443/api/files/view?" + urllib.parse.urlencode({"drive": "photos", "path": path}), timeout=60) as shown:
        assert shown.read() == picture and shown.headers["Content-Type"] == "image/jpeg"
    assert page("GET", "/api/alerts?after=0", key=key)["last"] >= 0 and len(page("GET", "/api/push")["key"]) > 80 and page("GET", "/api/phone")["state"] == "away-off"
    for file in ("phone.js", "sw.js", "specs.js", "manifest.json", "icon-192.png", "fonts/text.woff2"):
        with page.open("https://127.0.0.1:18443/" + file, timeout=60) as got:
            assert got.read(), file
    for device in page("GET", "/api/devices")["devices"]:
        page("DELETE", f"/api/devices/{device['id']}")
    say("A phone backs up a photo once, and gets its page and alerts")


def forward(ip, port, to):
    """Lets a program that only knows the usual ports reach the server."""
    def pump(a, b):
        try:
            while data := a.recv(1 << 18):
                b.sendall(data)
        except OSError:
            pass
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def listen():
        while True:
            a = door.accept()[0]
            try:
                b = socket.create_connection(("127.0.0.1", to), timeout=20)
            except OSError:
                a.close()
                continue
            b.settimeout(None)
            for x, y in ((a, b), (b, a)):
                threading.Thread(target=pump, args=(x, y), daemon=True).start()

    try:
        door = socket.create_server((ip, port), backlog=50)
    except OSError:       # once something else on the build machine had it
        print(subprocess.run(["sudo", "ss", "-tanp", f"( sport = :{port} )"], capture_output=True, text=True).stdout, flush=True)
        raise
    threading.Thread(target=listen, daemon=True).start()


def newest_apps(page, site):
    """The server fetches the newest apps with its own updates, and hands them to its people only."""
    subprocess.run([f"{CODE}/desktop/build-linux.sh", "site"], check=True, env={**os.environ, "DESKTOP_VERSION": "9.9.9"}, stdout=subprocess.DEVNULL)
    package(re.search(r"kuraboshi-([\d.]+)-installer", ISO).group(1))
    assert page("GET", "/api/updates")["key"] is False
    page("POST", "/api/updates", {"action": "check"})
    wait_for("the apps coming to the server", 200, lambda: page("GET", "/api/updates")["apps"].get("linux") == "9.9.9")
    with open("site/Kuraboshi-Linux.AppImage", "rb") as f:
        assert hashlib.sha256(page("GET", "/api/apps/Kuraboshi-Linux.AppImage", timeout=120)).digest() == hashlib.sha256(f.read()).digest()
    try:
        Page()("GET", "/api/apps/linux.json")
        raise AssertionError("The apps are there for strangers too.")
    except urllib.error.HTTPError as exc:
        assert exc.code == 401
    say("The server has the newest apps, for its own people only")


def linux_app(page):
    """Uses the Linux app on this PC, with real network drives from the server in the virtual one."""
    sudo = lambda *a, **k: subprocess.run(["sudo", *a], check=True, stdout=subprocess.DEVNULL, **k)
    sudo("apt-get", "install", "-yq", "xvfb", "dbus-daemon", "python3-websocket", "pkexec", "polkitd", "fuse3", "systemd-sysv")
    me = subprocess.run(["id", "-un"], capture_output=True, text=True, check=True).stdout.strip()
    # Stands in for typing the administrator's password
    sudo("tee", "/etc/polkit-1/rules.d/10-try.rules", input=f'polkit.addRule(function(a, s) {{ if (a.id == "org.freedesktop.policykit.exec" && s.user == "{me}") return polkit.Result.YES; }});\n', text=True)
    sudo("sysctl", "-qw", "net.ipv4.ip_unprivileged_port_start=443")
    for ip in ("127.0.0.2", "127.0.0.3"):
        forward(ip, 443, 18443)
        forward(ip, 445, 18445)
    user = page("POST", "/api/users", {"name": "Lina", "level": "member", "access": {"photos": 1, "nokaze": 2}, "away": True})
    Page()("POST", "/api/claim", {"name": "Lina", "code": user["code"], "password": PW})
    done = subprocess.run(["xvfb-run", "-a", "-s", "-screen 0 1280x860x24", "dbus-run-session", "--", "/usr/bin/python3", f"{CODE}/ci/desktop-test.py", f"{os.path.dirname(ISO)}/Kuraboshi-Linux.AppImage",
                           "linux-app", "127.0.0.2", "Lina", PW, "127.0.0.3"], env={**os.environ, "KURA_NEWER": "yes"}, timeout=900)
    if done.returncode:
        for what in (["sudo", "dmesg"], ["sudo", "journalctl", "-u", "kuraboshi-drives.service", "--no-pager"]):
            print("\n".join(subprocess.run(what, capture_output=True, text=True).stdout.splitlines()[-25:]), flush=True)
    assert done.returncode == 0, "The Linux app didn't work."
    say("The Linux app works with this server")


def network_drives(page, shell):
    """What the Windows app does, as far as the server is concerned."""
    online = "ONLINE" in shell("curl -sfo /dev/null -m 20 https://pkgs.tailscale.com/stable/ && echo ON''LINE")
    if online:       # a server that came from an older version doesn't have Samba yet
        shell("systemctl disable --now smbd; DEBIAN_FRONTEND=noninteractive apt-get purge -yq samba samba-vfs-modules samba-common-bin > /dev/null 2>&1; rm -rf /etc/samba", 300)

    def turn(part, action, wanted):
        page("POST", "/api/remote", {"action": action})
        until = time.time() + 400 * SLOW
        while time.time() < until:
            time.sleep(3)
            now = page("GET", "/api/remote")[part]
            if now["state"] == wanted and (wanted != "sign-in" or now["url"]):
                return now
            assert now["state"] != "failed", now
        raise AssertionError(f"{action} never finished: {now}")

    def smb(who, share, command):
        done = subprocess.run(["smbclient", "-p", "18445", "-U", f"{who['user']}%{who['password']}", f"//127.0.0.1/{share}", "-c", command], capture_output=True, text=True, timeout=60 * SLOW)
        return done.stdout + done.stderr

    turn("drives", "drives-on", "on")
    code = page("POST", "/api/users", {"name": "Sam", "level": "member", "access": {"photos": 1, "nokaze": 2}, "away": False})["code"]
    Page()("POST", "/api/claim", {"name": "Sam", "code": code, "password": PW})
    app = Page()
    paired = app("POST", "/api/devices/pair", {"name": "Sam", "password": PW, "device": "Test PC"})
    drives = app("POST", "/api/devices/drives", key=paired["token"])
    open("plan.txt", "w").write("first plan")
    out = smb(drives, "nokaze", "mkdir plans; put plan.txt plans/plan.txt; ls plans/*")
    assert "plan.txt" in out and "NT_STATUS" not in out, out
    assert page("GET", "/api/files/download?drive=nokaze&path=plans/plan.txt") == b"first plan"
    zipped = zipfile.ZipFile(io.BytesIO(page("GET", "/api/files/download-folder?drive=nokaze&path=plans")))
    assert zipped.testzip() is None and zipped.read("plans/plan.txt") == b"first plan", zipped.namelist()
    with open("copy.bin", "wb") as f:       # how fast a copy goes through everything: encryption, Samba and the storage
        for _ in range(24):
            f.write(os.urandom(1 << 24))
    began = time.monotonic()
    out = smb(drives, "nokaze", "put copy.bin copy.bin")
    fast = os.path.getsize("copy.bin") / 1e6 / (time.monotonic() - began)
    assert "NT_STATUS" not in out and fast > 40 / SLOW, f"{fast:.0f} MB a second. {out}"
    say(f"A copy to a network drive goes at {fast:.0f} MB a second")
    os.unlink("copy.bin")
    smb(drives, "nokaze", "del copy.bin")
    out = smb(drives, "photos", "get holiday.jpg got.jpg; put plan.txt no.txt")
    assert "ACCESS_DENIED" in out and os.path.getsize("got.jpg") == 3_000_000, out
    assert "NT_STATUS" in smb(drives, "plex", "ls")
    smb(drives, "nokaze", "del plans/plan.txt")
    gone = next(i for i in page("GET", "/api/trash")["items"] if i["path"] != "copy.bin")
    assert gone["path"] == "plans/plan.txt" and gone["who"] == "Sam on Test PC", gone
    page("POST", f"/api/trash/{gone['id']}/restore")
    assert "plan.txt" in smb(drives, "nokaze", "ls plans/*")
    # The app asks what is open before it takes a drive to another address.
    os.mkfifo("slowly")
    copying = subprocess.Popen(["smbclient", "-p", "18445", "-U", f"{drives['user']}%{drives['password']}", "//127.0.0.1/nokaze", "-c", "put slowly slow.bin"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with open("slowly", "wb", buffering=0) as f:
        f.write(b"x" * 500_000)
        wait_for("the open file showing", 30, lambda: app("GET", "/api/devices/open", key=paired["token"])["files"] == {"nokaze": 1})
    copying.wait(60)
    wait_for("the open file being gone", 30, lambda: app("GET", "/api/devices/open", key=paired["token"])["files"] == {})
    shell("sed -i '/multi channel/d' /etc/samba/smb.conf")       # as a server set up by an older version has it
    wait_for("the newer sharing settings", 60, lambda: page("GET", "/api/remote") and "server multi channel support = No" in shell("testparm -sv 2>/dev/null | grep -i multi.channel"))
    page("DELETE", f"/api/devices/{paired['id']}")
    assert "LOGON_FAILURE" in smb(drives, "nokaze", "ls")
    say("Network drives follow the rights, use the trash bin, and stop when a device is removed")
    if online and os.environ.get("GITHUB_ACTIONS"):
        linux_app(page)
    if online:
        assert turn("away", "away-on", "sign-in")["url"].startswith("https://login.tailscale.com/")
        turn("away", "away-off", "off")
        say("Away from home gets as far as its sign-in link")
    else:
        say("No internet here, so installing Samba, away from home, Minecraft and Plex were not tried")
    return online


LAST = []


def wait_for(what, seconds, check):
    until, got = time.time() + seconds * SLOW, None
    LAST.clear()
    while time.time() < until:
        got = check()
        if got:
            return got
        time.sleep(3)
    raise AssertionError(f"{what} never happened. {LAST}")


def minecraft(page, shell, site):
    """Three real servers as far as their EULA, which is not ours to accept. Then a
    pretend one that does everything after that."""
    by = page("GET", "/api/h/games")["games"][0]["by_flavor"]
    say(f"Newest versions: {', '.join(k + ' ' + v[0] for k, v in by.items())}")
    tries = [("Plain", by["Plain"][0]), ("Fabric", by["Fabric"][0]), ("NeoForge", by["NeoForge"][0]), ("NeoForge", "1.21.1"), ("Fabric", "1.20.1")]
    for n, (kind, version) in enumerate(tries, 901):
        java = 25 if version.split(".")[0] != "1" else 21 if version.startswith("1.21") else 17
        setup = json.dumps({"flavor": kind, "version": version})
        shell(f"install -d -o kuraboshi -g kuraboshi /srv/kura/minecraft /srv/kura/minecraft/{n} /srv/kura/minecraft/{n}/server; echo '{setup}' > /srv/kura/minecraft/{n}/setup.json; kuraboshi-helper game-start {n} 3 {java}")

        def finished():
            log = shell(f"journalctl -u kuraboshi-game@{n} -o cat --no-pager | grep EULA; journalctl -u kuraboshi-game@{n} -o cat --no-pager | cut -c1-300 | tail -n 40; systemctl show -p ActiveState,Result kuraboshi-game@{n}")
            # NeoForge ends with an error when its EULA isn't accepted, the others don't.
            if "agree to the EULA" in log:
                return log
            assert "Result=exit-code" not in log and "ActiveState=failed" not in log, log
            LAST[:] = [log[-3000:]]
            return None
        wait_for(f"{kind} {version} starting", 600, finished)
        shell(f"kuraboshi-helper game-forget {n}")
        say(f"{kind} {version} downloads and starts, as far as its EULA")

    subprocess.run(["javac", "--release", "17", "-d", "classes", f"{CODE}/ci/Server.java"], check=True)
    subprocess.run(["jar", "--create", "--file", "site/server.jar", "--main-class", "Server", "-C", "classes", "."], check=True)
    here, start = "/srv/kura/minecraft/1/server", json.dumps({"flavor": "Fabric", "version": "1.21.1", "start": ["-jar", "server.jar"]})
    shell(f"install -d -o kuraboshi -g kuraboshi /srv/kura/minecraft/1 {here}; curl -so {here}/server.jar http://10.0.2.2:{site.server_port}/server.jar; echo '{start}' > {here}/.kura-installed")
    v = page("POST", "/api/h/servers", {"name": "Test", "game": "Minecraft", "size": 2, "flavor": "Fabric", "version": "1.21.1", "eula": True})
    server = "/api/h/servers/" + str(v["id"])
    assert v["id"] == 1
    state = lambda wanted: lambda: page("GET", server)["state"] == wanted
    wait_for("the server running", 120, state("running"))
    c = page("GET", server + "/console")
    log = "\n".join(c["lines"])
    assert c["players"] == ["Tester"] and "folder /game" in log and "can't write to /etc" in log and ": true" not in log, log
    page("POST", server + "/players", {"name": "Neo_vite", "action": "allow"})
    wait_for("the command arriving", 30, lambda: "got whitelist add Neo_vite" in "\n".join(page("GET", server + "/console")["lines"]))
    page("PUT", server + "/mods/upload?name=test.jar", raw=b"mod")
    bid = page("POST", server + "/backups")["backups"][0]["id"]
    assert "got save-on" in "\n".join(page("GET", server + "/console")["lines"])
    page("POST", server + "/power", {"action": "stop"})
    assert page("GET", server)["state"] == "stopped" and "a saved world" in shell(f"cat {here}/world/level.dat")
    page("POST", server + "/backups/" + urllib.parse.quote(bid) + "/restore")
    assert "a saved world" not in shell(f"cat {here}/world/level.dat") and page("GET", server + "/mods")["mods"][0]["name"] == "test.jar"
    page("POST", server + "/power", {"action": "start"})
    wait_for("it running again", 60, state("running"))
    say("A Minecraft server runs shut in, takes commands, saves, is backed up and restored")
    return state("running")


def beammp(page, shell):
    """The real program, with a key that is made up. It is kept from asking BeamMP about it."""
    key = "00000000-1111-2222-3333-444444444444"
    shell("echo '127.0.0.1 backend.beammp.com auth.beammp.com check.beammp.com' >> /etc/hosts")
    v = page("POST", "/api/h/servers", {"name": "Friday drive", "game": "BeamMP", "size": 1, "key": key, "settings": {"map": "/levels/utah/info.json", "max-players": "6"}})
    n, server = v["id"], f"/api/h/servers/{v['id']}"
    lines = lambda: "\n".join(page("GET", server + "/console")["lines"])

    def running():
        now = page("GET", server)
        LAST[:] = [lines()[-3000:]]
        return now["state"] == "running" and now["max_players"] == 6
    wait_for("BeamMP starting", 400, running)
    say(f"BeamMP {v['version']} downloads and starts")
    # A plugin that looks around for what it shouldn't see, while the Minecraft server runs beside it
    # (not with io.popen: BeamMP itself hangs on that while it waits for a command)
    spy = """os.execute([[(ls /srv/kura/drives >/dev/null 2>&1 && echo SAW-DRIVES; cat /run/kuraboshi-game/key 2>/dev/null && echo SAW-KEY
for p in /proc/[0-9]*; do ls $p/root/game 2>/dev/null | grep -q world && echo SAW-WORLD; done; touch /etc/evil 2>/dev/null && echo WROTE-ETC; echo "LOOKED in $(pwd)") > looked.txt]])
local f = io.open("looked.txt")
print(f:read("*a"))
f:close()
"""
    page("PUT", server + "/mods/upload?kind=plugin&name=Spy.lua", raw=spy.encode())
    began = time.monotonic()
    page("POST", server + "/power", {"action": "restart"})
    took = time.monotonic() - began
    assert took < 40, f"Stopping took {took:.0f} seconds"
    wait_for("BeamMP starting again", 120, running)
    wait_for("the plugin looking around", 60, lambda: "LOOKED in /game" in lines())
    assert "SAW-" not in lines() and "WROTE" not in lines() and "gracefully shutting down" in lines(), lines()
    page("POST", server + "/command", {"text": "say Hello there"})
    wait_for("the command arriving", 30, lambda: "(to everyone) Hello there" in lines())
    found = shell(f"grep -rl {key} /srv/kura/minecraft/{n}/server /run/kuraboshi-games/{n} /etc/systemd /run/systemd; echo looked; stat -c %a /srv/kura/minecraft/{n}/key")
    assert "/srv" not in found.split("looked")[0].split("systemd;")[-1] and "600" in found, found
    bid = page("POST", server + "/backups")["backups"][0]["id"]
    page("POST", server + "/mods/remove", {"name": "Spy", "kind": "plugin"})
    page("POST", server + "/backups/" + urllib.parse.quote(bid) + "/restore")
    assert [m["name"] for m in page("GET", server + "/mods")["mods"]] == ["Spy"]
    page("POST", server + "/power", {"action": "stop"})
    assert page("GET", server)["state"] == "stopped"
    page("DELETE", server)
    say("A BeamMP server runs shut in, takes plugins and commands, keeps its key, stops, is backed up and restored")


def machines(page, shell):
    """A virtual PC inside the virtual PC, started from a disc that turns it off again."""
    page("POST", "/api/remote", {"action": "machines-on"})

    def ready():
        try:
            now = page("GET", "/api/remote")["machines"]
        except (OSError, ValueError):
            return False       # Kuraboshi starts again at the end of this
        assert now["state"] != "failed", now
        return now["state"] == "on" and page("GET", "/api/state")["machines"]
    wait_for("machines being set up", 900, ready)
    time.sleep(12)
    page.wait()
    os.makedirs("disc/boot/grub", exist_ok=True)
    for name, wait in (("off", 1), ("stay", 600)):
        open("disc/boot/grub/grub.cfg", "w").write(f"set timeout={wait}\nmenuentry 'Test disc' {{ halt }}\n")
        subprocess.run(["grub-mkrescue", "-o", f"{name}.iso", "disc"], check=True, capture_output=True)
        page("PUT", f"/api/files/upload?drive=nokaze&path={name}.iso", raw=open(f"{name}.iso", "rb").read())
    fast = page("GET", "/api/machines")["fast"]
    state = lambda mid: next(m for m in page("GET", "/api/machines")["machines"] if m["id"] == mid)["state"]
    for start in ("bios", "uefi"):
        m = page("POST", "/api/machines", {"name": "Test " + start, "start": start, "memory": 1, "cpus": 1, "size": 5, "iso_drive": "nokaze", "iso_path": "off.iso"})
        assert page("POST", f"/api/machines/{m['id']}/power", {"action": "on"})["state"] == "on"
        wait_for(f"the {start} machine starting from its disc and turning itself off", 400, lambda: state(m["id"]) == "off")
    b = {"name": "Stays", "start": "uefi", "memory": 1, "cpus": 1, "disk": "nvme", "iso_drive": "nokaze", "iso_path": "stay.iso", "iso_as": "dvd"}
    page("PUT", f"/api/machines/{m['id']}", b)
    page("POST", f"/api/machines/{m['id']}/points", {"text": "Fresh"})
    page("POST", f"/api/machines/{m['id']}/power", {"action": "image"})
    time.sleep(5)
    # Started from its image this once. After a restart, what was installed comes first.
    look = f"""
import json, socket
s = socket.socket(socket.AF_UNIX); s.connect("/run/kuraboshi-machines/{m['id']}/control"); f = s.makefile("rwb"); f.readline()
def ask(name, **a):
    f.write(json.dumps(dict(execute=name, arguments=a)).encode() + bytes([10])); f.flush()
    while True:
        r = json.loads(f.readline())
        if "event" not in r: return r.get("return")
ask("qmp_capabilities")
for part in ("main", "image"): print("place", ask("qom-get", path="/machine/peripheral/" + part, property="bootindex"))
"""
    order = shell(f"echo {base64.b64encode(look.encode()).decode()} | base64 -d | python3")
    assert "place 2" in order and "place 3" in order, order
    picture = page("GET", f"/api/machines/{m['id']}/picture?download")
    assert picture.startswith(b"\x89PNG"), picture[:50]
    sees = shell(f"P=$(systemctl show -p MainPID --value kuraboshi-machine@{m['id']}); nsenter -t $P -m ls /srv/kura; nsenter -t $P -m ls /vm; ps -o user= -p $P")
    assert "drives" not in sees and "disk.qcow2" in sees and "kuramac" in sees, sees
    page("POST", f"/api/machines/{m['id']}/power", {"action": "cut"})
    page("POST", f"/api/machines/{m['id']}/points/1")
    page("DELETE", f"/api/machines/{m['id']}")
    say(f"Virtual machines start from a disc in both ways, shut in, {'with' if fast else 'without'} hardware help")


PROBE = """
import http.server, os, pathlib, socket
def touch(host, port):
    try:
        socket.create_connection((host, port), 4).close()
        return "OPEN"
    except OSError as e:
        return type(e).__name__
class Answer(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        part = self.path.strip("/").split("/")
        note = pathlib.Path("/data/note")
        if part[0] == "keep": note.write_text(part[1])
        text = touch(part[0], int(part[1])) if len(part) == 2 and part[1].isdigit() else note.read_text() if note.exists() else os.environ["WORD"]
        self.send_response(200); self.end_headers(); self.wfile.write(text.encode())
http.server.ThreadingHTTPServer(("", int(os.environ["PORT"])), Answer).serve_forever()
"""


CLOUD = """import http.server, os, pathlib, shutil, sys
if sys.argv[1:] == ["backup", "/backup"]:
    os.makedirs("/backup/files", exist_ok=True)
    shutil.copy("/files/one", "/backup/files/one")
elif sys.argv[1:] == ["check", "/backup"]:
    sys.exit(pathlib.Path("/backup/files/one").read_text() != "one file")
else:
    pathlib.Path("/files/one").write_text("one file")
    http.server.ThreadingHTTPServer(("", int(os.environ["PORT"])), http.server.SimpleHTTPRequestHandler).serve_forever()
"""


def cloud_pool(page, only, cloud, up):
    """A pool that is only for Kuraboshi Cloud. Its files move there, also when that is cut short."""
    st = lambda: page("GET", "/api/storage")
    look = lambda: page("GET", f"/api/sites/{cloud['id']}")
    home = f"/srv/kura/websites/{cloud['id']}/data"
    source = lambda: only(f"findmnt -n -o SOURCE --target {home}")
    disk = next(d for d in st()["disks"] if d["serial"] == "FASTTEST1")
    page("POST", "/api/pools", {"name": "Customers", "layout": "single", "disks": [disk["id"]], "confirm": "ERASE", "cloud": True})
    pool = next(p for p in st()["pools"]["pools"] if p["name"] == "Customers")
    assert pool["for"] == "cloud", pool

    def refused(*args):
        try:
            page(*args)
        except urllib.error.HTTPError as exc:
            return exc.code == 409
    assert refused("POST", "/api/drives", {"name": "Other", "pool": pool["id"]}) and refused("POST", "/api/drives/photos/move", {"pool": pool["id"]})
    only(f"head -c 700M /dev/urandom > {home}/files/big; md5sum < {home}/files/big > /root/cloudsum; stat -c '%u %a' {home}/files {home}/files/one > /root/cloudstat", 300)

    def moved(to, cut):
        if cut:
            only("(for i in $(seq 3000); do grep -q 'Copying the files' /var/lib/kuraboshi-remote/move.json && break; sleep 0.02; done; sleep 0.1; systemctl kill -s KILL kuraboshi-fast@move; touch /run/cut) > /dev/null 2>&1 & true")
        page("POST", f"/api/sites/{cloud['id']}/move", {"pool": to})
        assert look()["state"] == "busy" and refused("POST", f"/api/sites/{cloud['id']}/power", {"action": "restart"})
        if cut:
            only("for i in $(seq 120); do [ -e /run/cut ] && break; sleep 1; done; rm -f /run/cut", 200)
        wait_for("Kuraboshi Cloud's files moving", 900, lambda: LAST.__setitem__(slice(None), [st()["pools"]["move"]]) or LAST[0]["state"] == "idle")
        assert not LAST[0].get("error"), LAST
        wait_for("Kuraboshi Cloud starting again after the move", 200, lambda: look()["state"] == "running")
        assert look()["place"]["pool"] == to, look()
        assert ("kurapool" in source()) == (to != "main"), source()
        assert "same" in only(f"md5sum < {home}/files/big | cmp - /root/cloudsum && stat -c '%u %a' {home}/files {home}/files/one | cmp - /root/cloudstat && echo 'sa''me'", 300)
        left = [n for n in only("ls -A /srv/kura").split() if n.startswith((".old", ".new"))]
        assert not left, left
    moved(pool["id"], cut=True)
    assert refused("DELETE", f"/api/pools/{pool['id']}?confirm=ERASE")
    say("Kuraboshi Cloud's files moved to a pool that is only for it, also after that was cut short")
    page("POST", f"/api/sites/{cloud['id']}/copies")
    wait_for("the nightly copy on the pool", 200, lambda: not page("GET", f"/api/sites/{cloud['id']}/copies")["night"]["doing"])
    assert not page("GET", f"/api/sites/{cloud['id']}/copies")["night"]["error"]

    # without its pool it must not begin again with nothing
    page("POST", f"/api/sites/{cloud['id']}/power", {"action": "stop"})
    only(f"zpool export kurapool{pool['id']}", 120)
    time.sleep(6)
    page("POST", f"/api/sites/{cloud['id']}/power", {"action": "start"})
    wait_for("it refusing to start", 120, lambda: look()["state"] in ("failed", "stopped") and any("isn't there" in line for line in page("GET", f"/api/sites/{cloud['id']}/log")["lines"]))
    assert look()["place"]["here"] is False and only(f"ls -A {home} | wc -l").split()[0] == "0"
    page("POST", f"/api/sites/{cloud['id']}/power", {"action": "stop"})
    only("/usr/local/sbin/kuraboshi-fast open", 120)
    time.sleep(6)
    page("POST", f"/api/sites/{cloud['id']}/power", {"action": "start"})
    up(cloud)
    assert "one file" in only(f"cat {home}/files/one")
    moved("main", cut=False)

    new = page("POST", "/api/sites", {"name": "Storage two", "kind": "cloud"})
    assert new["place"]["pool"] == pool["id"] and "kurapool" in only(f"findmnt -n -o SOURCE /srv/kura/websites/{new['id']}/data")
    page("DELETE", f"/api/sites/{new['id']}")
    page("DELETE", f"/api/sites/{cloud['id']}")
    page("DELETE", f"/api/pools/{pool['id']}?confirm=ERASE")
    assert "kurapool" not in only("zpool list -H; zfs list -H")
    say("A new one starts on that pool, and without the pool it waits instead of starting over")


def websites(page, shell):
    """Real websites in real containers: a simple one, apps that look around, and WordPress."""
    page("POST", "/api/remote", {"action": "sites-on"})

    def ready():
        now = page("GET", "/api/sites")
        assert now["state"] != "failed", now
        return now["state"] == "on"
    wait_for("websites being set up", 900, ready)
    only = lambda command, wait=60: shell(f"echo OUT''PUT; {command}", wait).split("OUTPUT", 1)[1]      # without the command itself
    get = lambda port, path="": only(f"curl -s -i -m 20 http://127.0.0.1:{port}/{path}; echo")

    def put(v, files):
        for name, text in files.items():
            page("PUT", f"/api/sites/{v['id']}/files?batch=abcdef123456&path={name}", raw=text.encode())
        page("POST", f"/api/sites/{v['id']}/files", {"text": "abcdef123456"})

    def up(v, seconds=600):
        def running():
            now = page("GET", f"/api/sites/{v['id']}")
            LAST[:] = ["\n".join(page("GET", f"/api/sites/{v['id']}/log")["lines"])[-3500:]]
            assert now["state"] not in ("failed", "stopped"), (now["state"], LAST)
            return now["state"] == "running"
        try:
            wait_for(v["name"] + " starting", seconds, running)
        except AssertionError:
            print(get(v["port"]), only("docker ps -a; docker network ls; networkctl --no-pager list; ip -br a; iptables -t mangle -S; iptables -S; docker logs --tail 20 kura-site-" + str(v["id"])), flush=True)
            raise
    simple = page("POST", "/api/sites", {"name": "Simple", "kind": "files"})
    put(simple, {"index.html": "<h1>Good morning</h1>", "404.html": "Not here", ".secret": "hidden"})
    up(simple, 240)
    assert "Good morning" in get(simple["port"]) and " 404" in get(simple["port"], "nothing") and "hidden" not in get(simple["port"], ".secret")
    say("A simple website runs")

    probe = page("POST", "/api/sites", {"name": "Probe", "kind": "app"})
    page("PUT", f"/api/sites/{probe['id']}", {"env": [{"key": "WORD", "value": "a$b and ${HOME}"}]})
    put(probe, {"app.py": PROBE})
    up(probe)
    assert "a$b and ${HOME}" in get(probe["port"]), get(probe["port"])
    at = shell("hostname -I").split()
    mine = next(a for a in at if a.startswith("10.0.2."))
    for where in (f"{mine}/443", f"{mine}/22", "10.0.2.2/22", f"{mine}/{simple['port']}", "10.213.128.66/8080", "10.213.128.129/443", "10.213.0.1/443", "169.254.169.254/80"):
        assert "TimeoutError" in get(probe["port"], where), (where, get(probe["port"], where))
    out = [get(probe["port"], w) for w in ("1.1.1.1/443", "github.com/443")]
    assert all("OPEN" in o for o in out), out
    who = only(f"ps -o uid= -p $(docker inspect -f '{{{{.State.Pid}}}}' kura-site-{probe['id']}); nsenter -t $(docker inspect -f '{{{{.State.Pid}}}}' kura-site-{probe['id']}) -m ls /srv /app")
    assert re.search(r"\b[1-9]\d{5,}\b", who) and "app.py" in who and "kura" not in who, who
    get(probe["port"], "keep/before")
    base = f"/api/sites/{probe['id']}/copies"
    page("POST", base)
    rested = lambda: page("GET", f"/api/sites/{probe['id']}")["state"] == "running" and not page("GET", f"/api/sites/{probe['id']}")["trouble"]
    time.sleep(3)
    wait_for("the backup", 120, rested)
    get(probe["port"], "keep/after")
    assert "after" in get(probe["port"])
    page("POST", f"{base}/{page('GET', base)['copies'][0]['id']}")
    time.sleep(3)
    wait_for("going back", 120, lambda: rested() and "before" in get(probe["port"]))
    page("DELETE", f"/api/sites/{probe['id']}")
    assert f"/{probe['id']}" not in only("ls -d /srv/kura/websites/*") and str(probe["port"]) not in only("docker ps --format '{{.Ports}}'")
    say("An app can reach the internet, but not the server, the home network or other websites. Its backup works")

    node = page("POST", "/api/sites", {"name": "Node", "kind": "app"})
    put(node, {"package.json": json.dumps({"name": "x", "version": "1.0.0", "scripts": {"start": "node index.js"}, "dependencies": {"ms": "2.1.3"}}),
               "index.js": "require('http').createServer((q, r) => r.end('two days: ' + require('ms')('2 days'))).listen(process.env.PORT)"})
    up(node)
    assert "two days: 172800000" in get(node["port"]), get(node["port"])
    page("DELETE", f"/api/sites/{node['id']}")
    say("A Node app is built and runs")

    blog = page("POST", "/api/sites", {"name": "Blog", "kind": "wordpress"})
    up(blog, 900)
    wait_for("WordPress asking for its setup", 200, lambda: "wp-admin/install.php" in get(blog["port"]))
    form = "weblog_title=Blog&user_name=olive&admin_password=practice-pass-1&admin_password2=practice-pass-1&pw_weak=1&admin_email=a%40example.com&blog_public=0"
    shell(f"curl -s -m 60 -d '{form}' 'http://127.0.0.1:{blog['port']}/wp-admin/install.php?step=2' | tail -c 300", 120)
    assert "<title>Blog" in get(blog["port"]) and "127.0.0.1" in get(blog["port"]), get(blog["port"])
    page("POST", f"/api/sites/{blog['id']}/power", {"action": "restart"})
    up(blog)
    wait_for("WordPress remembering", 200, lambda: "<title>Blog" in get(blog["port"]))
    page("DELETE", f"/api/sites/{blog['id']}")
    say("WordPress is set up, and remembers it")

    # Kuraboshi Cloud's code isn't in here, so a stand-in answers to the same commands.
    cloud = page("POST", "/api/sites", {"name": "Storage", "kind": "cloud"})
    put(cloud, {"Dockerfile": "FROM python:3.13-slim\nWORKDIR /site\nCOPY nokaze_cloud ./nokaze_cloud\nRUN useradd --uid 1000 cloud\nUSER cloud\nCMD [\"python\", \"-m\", \"nokaze_cloud\"]\n", "nokaze_cloud/__main__.py": CLOUD})
    up(cloud)
    night = lambda: page("GET", f"/api/sites/{cloud['id']}/copies")["night"]
    wait_for("the first nightly copy, by itself", 300, lambda: LAST.__setitem__(slice(None), [night()]) or night().get("checked"))
    now = night()
    assert now["at"] and not now["error"] and not now["damage"], now
    assert "one file" in only(f"cat /srv/kura/websites/{cloud['id']}/data/backup/files/one") and page("GET", f"/api/sites/{cloud['id']}")["state"] == "running"
    say("Kuraboshi Cloud's nightly copy runs by itself")
    cloud_pool(page, only, cloud, up)

    # Cloudflare's own program, to a throwaway address, since there is no account here. It may be busy, so this only tells.
    shell("docker pull -q cloudflare/cloudflared:latest", 200)
    shell(f"docker run -d --name try --network kura-site-{simple['id']} --read-only --cap-drop ALL cloudflare/cloudflared:latest tunnel --no-autoupdate --url http://site-{simple['id']}:8080", 60)
    found = None
    for _ in range(20):
        time.sleep(3)
        found = found or re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", shell("docker logs try 2>&1 | tail -n 40"))
        if found:
            try:
                assert b"Good morning" in urllib.request.urlopen(found[0], timeout=15).read()
                say("Visitors get in through Cloudflare")
                break
            except OSError as exc:
                LAST[:] = [str(exc)]
    else:
        say(f"Cloudflare's throwaway address couldn't be tried ({found and found[0]}, {LAST})")
    shell("docker rm -f try; docker image rm cloudflare/cloudflared:latest; docker image prune -af")
    return lambda: "Good morning" in get(simple["port"])


def extra_pools(page, shell, photo):
    """A second pool: a new shared drive on it, and one that moves there and back."""
    st = lambda: page("GET", "/api/storage")
    move = lambda: LAST.__setitem__(slice(None), [st()["pools"]["move"]]) or LAST[0]
    get = lambda drive, path: page("GET", f"/api/files/download?drive={drive}&path={path}")
    put = lambda drive, path, data: page("PUT", f"/api/files/upload?drive={drive}&path={path}", raw=data)
    where = lambda key: st()["pools"]["drives"].get(key, {}).get("pool", "main")
    disk = next(d for d in st()["disks"] if d["serial"] == "FASTTEST1")
    page("POST", "/api/pools", {"name": "Archive", "layout": "single", "disks": [disk["id"]], "confirm": "ERASE"})
    pool = next(p for p in st()["pools"]["pools"] if p["name"] == "Archive")
    assert pool["health"] == "ONLINE" and pool["size"] > 20e9
    key = page("POST", "/api/drives", {"name": "Work files", "pool": pool["id"]})["key"]
    assert "kurapool1/drive-work-files" in shell(f"findmnt -n -o SOURCE /srv/kura/drives/{key}")
    put(key, "plan.txt", b"a plan")
    page("POST", "/api/files/delete", {"drive": key, "path": "plan.txt"})
    item = next(i for i in page("GET", "/api/trash")["items"] if i["drive"] == key)
    assert item["id"] in shell(f"ls /srv/kura/drives/{key}/.kura-store/trash") and [e["name"] for e in page("GET", f"/api/files?drive={key}&path=")["entries"]] == []
    page("POST", f"/api/trash/{item['id']}/restore")
    assert get(key, "plan.txt") == b"a plan"

    # over the network, as the Windows app does it
    paired = Page()("POST", "/api/devices/pair", {"name": "Olive", "password": PW, "device": "Pool PC"})
    smb = Page()("POST", "/api/devices/drives", key=paired["token"])
    open("net.txt", "w").write("from Windows")
    ask = lambda share, command: subprocess.run(["smbclient", "-p", "18445", "-U", f"{smb['user']}%{smb['password']}", f"//127.0.0.1/{share}", "-c", command], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60 * SLOW).stdout
    LAST[:] = [ask(key, "put net.txt net.txt")]
    assert "putting file" in LAST[0], LAST
    assert get(key, "net.txt") == b"from Windows"
    ask(key, "del net.txt")
    wait_for("the deleted file reaching the trash bin", 60, lambda: any(i["path"] == "net.txt" for i in page("GET", "/api/trash")["items"]))
    assert ".kura" not in ask(key, "ls")

    # a drive that was on the main storage moves, and the power goes out in the middle
    page("POST", "/api/files/delete", {"drive": "photos", "path": "holiday.jpg"})
    old_trash = next(i for i in page("GET", "/api/trash")["items"] if i["drive"] == "photos")["id"]
    put("photos", "holiday.jpg", photo)
    shell("head -c 700M /dev/urandom > /srv/kura/drives/photos/big; chown kuraboshi:kuraboshi /srv/kura/drives/photos/big; md5sum < /srv/kura/drives/photos/big > /root/sum", 300)

    def moved(to, cut):
        if cut:         # armed first, because small moves are over in a second
            shell("(for i in $(seq 1200); do grep -q 'Copying the files' /var/lib/kuraboshi-remote/move.json && break; sleep 0.02; done; sleep 0.1; systemctl kill -s KILL kuraboshi-fast@move; touch /run/cut) > /dev/null 2>&1 & true")
        page("POST", "/api/drives/photos/move", {"pool": to})
        if cut:
            shell("for i in $(seq 60); do [ -e /run/cut ] && break; sleep 1; done; rm -f /run/cut", 120)
            try:
                put("photos", "no.txt", b"no")
                raise AssertionError("A drive could be written to while it was moving.")
            except urllib.error.HTTPError as exc:
                assert exc.code == 503, exc.code
            time.sleep(16)
            wait_for("that being noticed", 60, lambda: move()["state"] == "interrupted")
            page("POST", "/api/drives/photos/move", {"pool": to})
        wait_for("photos moving", 900, lambda: move()["state"] == "idle")
        assert not move().get("error"), move()
        assert where("photos") == to and get("photos", "holiday.jpg") == photo
        assert "same" in shell("md5sum < /srv/kura/drives/photos/big | cmp - /root/sum && echo 'sa''me'", 300)
        left = [n for n in shell("ls -A /srv/kura").split() if n.startswith((".old", ".new"))]
        assert not left, left
    moved(pool["id"], cut=True)
    page("POST", f"/api/trash/{old_trash}/restore")         # put in the bin on the other pool
    wait_for("the moved drive being back in File Explorer", 90, lambda: "putting file" in ask("photos", "put net.txt net.txt"))
    assert get("photos", "net.txt") == b"from Windows"
    try:
        page("DELETE", f"/api/pools/{pool['id']}?confirm=ERASE")
        raise AssertionError("A pool with files on it could be let go.")
    except urllib.error.HTTPError as exc:
        assert exc.code == 409, exc.code
    moved("main", cut=True)
    page("DELETE", f"/api/devices/{paired['id']}")
    page("POST", "/api/files/delete", {"drive": key, "path": "plan.txt"})
    page("DELETE", f"/api/drives/{key}")
    page("DELETE", f"/api/pools/{pool['id']}?confirm=ERASE")
    shell("rm /srv/kura/drives/photos/big")
    assert "kurapool" not in shell("zpool list -H; zfs list -H").split("\n", 1)[1] and not next(d for d in st()["disks"] if d["serial"] == "FASTTEST1")["in_use"]
    say("Extra pools: shared drives live on them, move there and back, and go on after a power cut")


FILES = {"minecraft/77/server/world/level.dat": "a world", "machines/77/box/notes.txt": "a machine"}


def fast_space(page, shell):
    """Move worlds and machines to a faster drive, copy them at night, and move back.
    Twice the power goes out in the middle."""
    now = lambda: page("GET", "/api/storage")["fast"]
    do = lambda action, **more: page("POST", "/api/storage/fast", {"action": action, **more})
    LAST_STATE = lambda wanted: lambda: LAST.__setitem__(slice(None), [now()]) or now().get("state") == wanted

    using = [shell]          # the server is started again later on, with a new screen

    def intact(**changed):
        shell = using[0]
        for path, text in {**FILES, **changed}.items():
            assert text in shell(f"cat /srv/kura/{path}").split("\n", 1)[1], path
        got = shell("stat -c 'owner %U' /srv/kura/minecraft/77/server; du -m --apparent-size /srv/kura/machines/77/box/disk; du -m /srv/kura/machines/77/box/disk; md5sum /srv/kura/machines/77/box/big /root/big", 300)
        assert "owner kuragame" in got and "2000" in got and len(set(re.findall(r"^([0-9a-f]{32}) ", got, re.M))) == 1, got

    def cut(action):
        """The power goes out while files are moving."""
        shell(f"for i in $(seq 900); do grep -q 'Moving machines' /var/lib/kuraboshi-remote/fast.json && break; sleep 0.1; done; sleep 0.3; systemctl kill -s KILL kuraboshi-fast@{action}", 120)
        wait_for("that being noticed", 60, LAST_STATE("interrupted"))
        do("again")

    shell("id kuragame || useradd --system -U kuragame; mkdir -p /srv/kura/minecraft /srv/kura/machines; chown kuraboshi:kuraboshi /srv/kura/minecraft /srv/kura/machines")
    for path, text in FILES.items():
        shell(f"mkdir -p /srv/kura/{os.path.dirname(path)}; echo '{text}' > /srv/kura/{path}")
    shell("chown -R kuragame:kuraboshi /srv/kura/minecraft/77/server; truncate -s 2000M /srv/kura/machines/77/box/disk; head -c 900M /dev/urandom > /root/big; cp /root/big /srv/kura/machines/77/box/big", 300)
    disk = next(d for d in page("GET", "/api/storage")["disks"] if d["serial"] == "FASTTEST1")
    assert disk["m2"] and not disk["in_use"]
    do("on", disk=disk["id"], confirm="ERASE")
    cut("on")
    wait_for("fast space", 900, LAST_STATE("on"))
    assert "kurafast/minecraft" in shell("findmnt -n -o SOURCE /srv/kura/minecraft") and "kurafast/machines" in shell("findmnt -n -o SOURCE /srv/kura/machines")
    intact()
    wait_for("the first copy", 300, lambda: now().get("copied_at") and not now().get("copying"))
    first = now()["copied_at"]
    shell("echo 'a newer world' > /srv/kura/minecraft/77/server/world/level.dat")
    do("copy")
    wait_for("the next copy", 300, lambda: now().get("copied_at", 0) > first and not now().get("copying"))
    assert not now().get("copy_error"), now()
    do("off")
    cut("off")
    wait_for("everything moved back", 900, LAST_STATE("off"))
    newer = {"minecraft/77/server/world/level.dat": "a newer world"}
    intact(**newer)
    assert "kurafast" not in shell("zpool list -H; zfs list -H").split("\n", 1)[1]
    do("on", disk=disk["id"], confirm="ERASE")
    wait_for("fast space again", 900, LAST_STATE("on"))
    intact(**newer)
    wait_for("its copy", 300, lambda: now().get("copied_at") and not now().get("copying"))
    first = now()["copied_at"]
    quick = page("POST", "/api/drives", {"name": "Quick", "pool": "fast"})["key"]
    page("PUT", f"/api/files/upload?drive={quick}&path=note.txt", raw=b"on the fast drive")
    do("copy")
    wait_for("a copy with the shared drive in it", 300, lambda: now().get("copied_at", 0) > first and not now().get("copying"))
    assert not now().get("copy_error"), now()
    on_quick = lambda: page("GET", f"/api/files/download?drive={quick}&path=note.txt") == b"on the fast drive"
    say("Fast space: moves there and back, copies at night, and goes on after a power cut")

    def lost(page, shell):
        using[0] = shell
        wait_for("the drive being missed", 60, LAST_STATE("missing"))
        assert "Permission denied" in shell("setpriv --reuid kuraboshi --regid kuraboshi --clear-groups touch /srv/kura/minecraft/x")
        do("recover")
        wait_for("the copy coming back", 900, LAST_STATE("off"))
        intact(**newer)
        assert on_quick(), "The shared drive on the fast drive wasn't brought back."
        shell("echo 'after the loss' > /srv/kura/minecraft/77/server/world/level.dat")
        say("The fast drive was taken out, and the last copy brought everything back")

    def returned(page, shell):
        using[0] = shell
        assert now()["state"] == "off", now()
        intact(**{"minecraft/77/server/world/level.dat": "after the loss"})
        assert not next(d for d in page("GET", "/api/storage")["disks"] if d["serial"] == "FASTTEST1")["in_use"]
        assert on_quick()
        say("The old drive came back and didn't get in the way")
        disk = next(d for d in page("GET", "/api/storage")["disks"] if d["serial"] == "FASTTEST1")
        page("POST", "/api/pools", {"name": "Second", "layout": "single", "disks": [disk["id"]], "confirm": "ERASE"})
        assert page("POST", "/api/drives", {"name": "Films", "pool": "1"})["key"] == "films"
        page("PUT", "/api/files/upload?drive=films&path=film.mkv", raw=b"a film")

    film = lambda: page("GET", "/api/files/download?drive=films&path=film.mkv")
    second = lambda: next((p for p in page("GET", "/api/storage")["pools"]["pools"] if p["name"] == "Second"), None)

    def without(page, shell):
        assert second()["missing"] and on_quick()
        try:
            film()
            raise AssertionError("A film was read from a pool that isn't there.")
        except urllib.error.HTTPError as exc:
            assert exc.code == 503, exc.code
        assert "Permission denied" in shell("setpriv --reuid kuraboshi --regid kuraboshi --clear-groups touch /srv/kura/drives/films/x")

    def with_it(page, shell):
        assert second()["health"] == "ONLINE" and film() == b"a film"
        say("A pool that is missing stops only its own shared drives, and is back when its drive is")

    def let_go(page, shell):
        page("DELETE", "/api/pools/1?confirm=ERASE")
        assert second() is None and not any(d["key"] == "films" for d in page("GET", "/api/drives")["drives"])

    def not_back(page, shell):
        assert second() is None and "kurapool" not in shell("zpool list -H").split("\n", 1)[1]
        assert not next(d for d in page("GET", "/api/storage")["disks"] if d["serial"] == "FASTTEST1")["in_use"]
        say("A lost pool can be let go, and doesn't come back by itself")
    return [(lost, False), (returned, True), (without, False), (with_it, True), (let_go, False), (not_back, True)]


def plex(page, shell):
    page("POST", "/api/remote", {"action": "plex-on"})

    def ready():
        p = page("GET", "/api/remote")["plex"]
        assert p["state"] != "failed", p
        return p.get("ready")
    wait_for("Plex starting", 600, ready)
    page("PUT", "/api/files/upload?drive=plex&path=film.mkv", raw=b"film")
    sees = shell("P=$(systemctl show -p MainPID --value plexmediaserver); nsenter -t $P -m setpriv --reuid plex --regid plex --groups $(id -g kuraboshi) sh -c 'cat /media/plex/film.mkv; echo; touch /media/plex/x; ls /srv/kura/drives; ls /var/lib/kuraboshi'")
    assert re.search(r"^film\s*$", sees, re.M) and "Read-only file system" in sees and sees.count("Permission denied") + sees.count("cannot access") >= 2, sees
    try:
        page("POST", "/api/plex/claim", {"text": "claim-notarealcode12345"})
        raise AssertionError("Plex took a made-up code")
    except urllib.error.HTTPError as exc:
        assert exc.code == 502, exc.code
    say("Plex is installed, sees only the Plex drive, and can't change it")


def sign_in(vm):
    def shell(command, wait=60):
        vm.sendline(command + "; echo DONE-$((40+2))")
        vm.expect("DONE-42", timeout=wait * SLOW)
        return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]|\r", "", vm.before)

    for _ in range(4):       # the screen redraws itself once Kuraboshi has started, which clears what was typed
        vm.sendline("admin")
        if vm.expect(["Password:", pexpect.TIMEOUT], timeout=25 * SLOW) == 0:
            break
    else:
        raise SystemExit("The server's screen never asked for the password: " + vm.before[-1500:])
    time.sleep(1)
    vm.sendline(ADMIN)
    vm.expect(r"\$ ")
    vm.sendline("sudo -i")
    vm.expect("password for admin:")
    time.sleep(1)
    vm.sendline(ADMIN)
    vm.expect("# ")
    return shell


def look(vm):
    """It never answered: show its screen, then start it again where its messages can be read."""
    import base64
    try:
        subprocess.run(["python3", "-c", "import socket,time; s=socket.socket(socket.AF_UNIX); s.connect('monitor'); s.send(b'screendump screen.png -f png\\n'); time.sleep(3)"])
        print("SCREEN", base64.b64encode(open("screen.png", "rb").read()).decode())
    except OSError as exc:
        print("no picture:", exc)
    vm.close(force=True)
    vm = machine("-kernel", "vmlinuz", "-initrd", "initrd", "-append", "root=LABEL=kura-system ro console=ttyS0", log="look.log")
    try:
        vm.expect("login:")
        time.sleep(20)
        shell = sign_in(vm)
        print(shell("journalctl -b -u kuraboshi --no-pager | tail -n 60; ip -br addr; systemctl --failed --no-pager; journalctl -b -1 -p 4 --no-pager | tail -n 40"))
    except (pexpect.TIMEOUT, pexpect.EOF):
        print(vm.before[-4000:])


def main():
    version = re.search(r"kuraboshi-([\d.]+)-installer", ISO).group(1)
    major, minor, build = (int(n) for n in version.split("."))
    say(f"Testing {version}, {'with' if FAST else 'without'} hardware help")
    subprocess.run(["xorriso", "-osirrox", "on", "-indev", ISO, "-extract", "/boot/vmlinuz", "vmlinuz", "-extract", "/boot/initrd", "initrd"], check=True, capture_output=True)
    for name in ("boot", "sas1", "sas2", "sas3", "sas4", "fast"):
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", f"{name}.qcow2", "25G" if name == "fast" else "20G"], check=True)

    vm = machine("-kernel", "vmlinuz", "-initrd", "initrd", "-append", "boot=kura console=ttyS0", "-drive", f"file={ISO},if=none,id=u,format=raw,readonly=on",
                 "-device", "qemu-xhci", "-device", "usb-storage,drive=u", "-no-reboot", log="1-install.log")
    for question, answer in ((r"Number \(1 to 6\):", "1"), ("go back:", "ERASE"), ("Password:", ADMIN), ("again:", ADMIN), ("Time zone:", "1")):
        vm.expect(question)
        time.sleep(0.5)
        vm.send(answer + "\r")
    if vm.expect(["Kuraboshi is installed", "It didn't work"], timeout=300 * SLOW):
        vm.expect("Press Enter")
        raise SystemExit("Installing failed: " + vm.before)
    vm.send("\r")
    vm.expect(pexpect.EOF, timeout=60 * SLOW)
    say("Installed from the stick")

    vm = machine(log="2-first-start.log")
    page = Page()
    try:
        assert page.wait()["needs_code"]
    except (SystemExit, AssertionError):
        look(vm)
        raise
    say("Started from its own drive")
    vm.close(force=True)

    vm = machine("-kernel", "vmlinuz", "-initrd", "initrd", "-append", "root=LABEL=kura-system ro console=ttyS0", log="3-use.log")
    vm.expect("Setup code")       # the screen redraws itself when this appears, which clears what was typed
    vm.expect("login:")
    time.sleep(2)
    page.wait()

    shell = sign_in(vm)
    code = re.search(r"\b([A-Z2-9]{4}-[A-Z2-9]{4})\b", shell("cat /run/kuraboshi/setup-code")).group(1)
    assert code in shell("cat /etc/issue"), "The setup code isn't on the server's screen."
    assert "Los_Angeles" in shell("cat /etc/timezone")
    page("POST", "/api/setup", {"name": "Olive", "password": PW, "code": code})
    disks = [d for d in page("GET", "/api/storage")["disks"] if not d["m2"]]
    assert len(disks) == 4
    page("POST", "/api/storage/create", {"layout": "raidz1", "disks": [d["id"] for d in disks], "confirm": "ERASE"})
    photo = os.urandom(3_000_000)
    page("PUT", "/api/files/upload?drive=photos&path=holiday.jpg", raw=photo)
    intact = lambda: page("GET", "/api/files/download?drive=photos&path=holiday.jpg") == photo
    assert intact()
    say("Made the storage and saved a file")
    speed(page, shell)
    phones(page)
    system_page(page)
    os.makedirs("site", exist_ok=True)
    quiet = type("Quiet", (http.server.SimpleHTTPRequestHandler,), {"log_message": lambda *a: None})
    site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(quiet, directory="site"))
    threading.Thread(target=site.serve_forever, daemon=True).start()
    shell(f"mkdir -p /etc/kuraboshi; echo http://10.0.2.2:{site.server_port} > /etc/kuraboshi/update-source")
    newest_apps(page, site)
    online = network_drives(page, shell)
    extra_pools(page, shell, photo)
    playing = open_still = lambda: True
    if online:
        open_still = websites(page, shell)
        machines(page, shell)
        plex(page, shell)
        playing = minecraft(page, shell, site)
        beammp(page, shell)
    restarts = fast_space(page, shell)
    wait_for("the Minecraft server coming back after moving", 120, playing)
    newer, broken = f"{major}.{minor}.{build + 1}", f"{major}.{minor}.{build + 2}"
    assert page("GET", "/api/updates")["installed"] == version
    package(newer)
    assert update(page, "now")["installed"] == newer and intact()
    assert playing(), "The Minecraft server didn't survive the update."
    assert open_still(), "The website didn't survive the update."
    say("Updated itself")
    package(broken, broken=True)
    result = update(page, "now")
    assert result["installed"] == newer and result["new"] is None and intact()
    say("Recovered from a broken version")
    assert update(page, "back")["installed"] == version and intact()
    say("Went back one version")
    assert "kuraboshi-update@nightly" in shell("systemctl list-timers --all --no-pager | cat")
    shell("systemctl reset-failed 'kuraboshi-fast@*'")       # the power cuts above
    failed = shell("systemctl --failed --no-legend --plain | cat")
    assert ".service" not in failed.split("DONE", 1)[-1].replace("systemctl --failed", ""), failed
    for n, (check, there) in enumerate(restarts):
        page("POST", "/api/power", {"action": "shutdown"})
        vm.expect(pexpect.EOF, timeout=120 * SLOW)
        vm = machine("-kernel", "vmlinuz", "-initrd", "initrd", "-append", "root=LABEL=kura-system ro console=ttyS0", log=f"{4 + n}-fast.log", fast=there)
        vm.expect("login:")
        page.wait()
        time.sleep(8 * SLOW)
        again = sign_in(vm)
        check(page, again)
        if online and n == 0:
            wait_for("the website coming back after the server was off", 200, lambda: page("GET", "/api/sites")["sites"][0]["state"] == "running")
            assert "Good morning" in again("curl -s http://127.0.0.1:8100/")
            say("A website comes back by itself after the server was off")
    page("POST", "/api/power", {"action": "shutdown"})
    vm.expect(pexpect.EOF, timeout=120 * SLOW)
    say("Shut down safely. All good.")


if __name__ == "__main__":
    try:
        main()
    except (pexpect.TIMEOUT, pexpect.EOF, AssertionError, urllib.error.HTTPError) as exc:
        import traceback
        print("".join(f for f in traceback.format_tb(exc.__traceback__) if "vm-test.py" in f))
        say(f"FAILED: {type(exc).__name__} {str(exc)[-5000:]}")
        if isinstance(exc, urllib.error.HTTPError):
            print(exc.read()[:500])
        raise SystemExit(1)
