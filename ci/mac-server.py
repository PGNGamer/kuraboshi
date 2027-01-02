"""A Kuraboshi server on a throwaway Mac, for trying the Mac app against real network drives:
sudo python mac-server.py APPS. APPS is a folder with the apps it hands out. Samba from Homebrew does the sharing, set up like the real server's.
On a Mac with Intel, where Samba would have to be compiled first, macOS's own file sharing does it.
127.0.0.2 plays the home address and 127.0.0.3 the way in from outside.
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import uvicorn  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from kuraboshi.api import create_app  # noqa: E402
from kuraboshi.system import LinuxSystem  # noqa: E402

HOME, OUTSIDE, PW = "127.0.0.2", "127.0.0.3", "correct horse battery"
WORK = Path(tempfile.mkdtemp(dir="/private/tmp"))
POOL, CONF = WORK / "pool", WORK / "smb.conf"
OWN = os.uname().machine == "x86_64"
BREW = Path("/opt/homebrew/opt/samba")
POOL.mkdir()
WORK.chmod(0o755)


def sh(*a, **k):
    return subprocess.run([str(x) for x in a], check=True, capture_output=True, text=True, **k).stdout


def configure(shares):
    CONF.write_text(f"""[global]
   server role = standalone server
   interfaces = lo0 {HOME}/8 {OUTSIDE}/8
   smb ports = 445
   disable netbios = yes
   server min protocol = SMB3
   server smb encrypt = required
   map to guest = never
   force user = root
   private dir = {WORK}
   state directory = {WORK}
   cache directory = {WORK}
   lock directory = {WORK}
   pid directory = {WORK}
   ncalrpc dir = {WORK}/rpc
   log file = {WORK}/smb.log
   log level = 1
   load printers = no
   disable spoolss = yes
""" + "".join(f"\n[{s['key']}]\n   path = {POOL}/drives/{s['key']}\n   valid users = {' '.join(s['view'] + s['edit'])}\n   read only = yes\n   write list = {' '.join(s['edit'])}\n"
              for s in shares if s["view"] or s["edit"]))


def share(plan, users):
    """The same with macOS's own file sharing."""
    for user, pw in plan["passwords"].items():
        if user not in users:
            users[user] = True
            sh("sysadminctl", "-addUser", user, "-password", pw, "-home", "/var/empty", "-shell", "/usr/bin/false")
        sh("pwpolicy", "-u", user, "-sethashtypes", "SMB-NT", "on")
        sh("dscl", ".", "-passwd", f"/Users/{user}", pw)
    for s in plan["shares"]:
        at = POOL / "drives" / s["key"]
        subprocess.run(["sharing", "-r", s["key"]], capture_output=True)
        if s["view"] or s["edit"]:
            at.chmod(0o777 if s["edit"] else 0o755)
            sh("sharing", "-a", at, "-S", s["key"], "-n", s["key"], "-s", "001", "-g", "000")


class MacShares:
    """Stands in for the server's helper."""

    users = {}

    def __call__(self, *args, stdin=None):
        if args[0] == "pool":
            return {"state": "ready", "health": "ONLINE", "members": [], "note": ""}
        if args[0] == "disks":
            return []
        if args[0] == "remote":
            return {"drives": {"state": "on"}, "away": {"state": "on", "ip": OUTSIDE, "name": "kuraboshi.example.ts.net", "online": True}}
        if args[0] == "open-files":
            return {"files": {"nokaze": 1} if Path("/tmp/kura-open").exists() else {}}
        if args[0] == "shares":
            plan = json.loads(stdin)
            if OWN:
                share(plan, self.users)
                return {"ok": True}
            for user, pw in plan["passwords"].items():
                if user not in self.users:
                    self.users[user] = 700 + len(self.users)
                    for what in (["UniqueID", self.users[user]], ["PrimaryGroupID", 20], ["UserShell", "/usr/bin/false"], ["NFSHomeDirectory", "/var/empty"]):
                        sh("dscl", ".", "-create", f"/Users/{user}", *what)
                sh(BREW / "bin/smbpasswd", "-c", CONF, "-a", "-s", user, input=f"{pw}\n{pw}\n")
            configure(plan["shares"])
            subprocess.run(["pkill", "-HUP", "smbd|samba-dot-org"])
        return {"ok": True}


configure([])
for ip in (HOME, OUTSIDE):
    sh("ifconfig", "lo0", "alias", ip)
(WORK / "rpc").mkdir()
if OWN:
    sh("launchctl", "enable", "system/com.apple.smbd")
    subprocess.run(["launchctl", "bootstrap", "system", "/System/Library/LaunchDaemons/com.apple.smbd.plist"])
    smbd = subprocess.Popen(["sleep", "100000"])
else:
    smbd = subprocess.Popen([str(next((BREW / "sbin").glob("*smbd"))), "-s", str(CONF), "--foreground", "--no-process-group", "--debug-stdout"])
for part in (WORK, POOL):
    part.chmod(0o755)
system = LinuxSystem(MacShares(), POOL)
system.CACHE, system.ready, system.apps = -1, lambda: True, Path(sys.argv[1]).resolve()
app = create_app(WORK / "data", system, watch_heat=False)
app.state.core.setup_code = "ABCD-EFGH"
c = TestClient(app, headers={"X-Kuraboshi": "1"})


def post(path, **body):
    r = c.post(path, json=body)
    assert r.status_code < 300, (path, r.text)
    return r.json()


post("/api/setup", name="Wynn", password=PW, code="ABCD-EFGH")
app.state.core.prepare_storage()
code = post("/api/users", name="Sam", level="member", access={"photos": 1, "nokaze": 2}, away=True)["code"]
post("/api/claim", name="Sam", code=code, password=PW)
sh("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "30", "-subj", "/CN=kuraboshi.local", "-keyout", WORK / "k", "-out", WORK / "c")
for ip in (HOME, OUTSIDE):
    threading.Thread(target=uvicorn.Server(uvicorn.Config(app, host=ip, port=443, ssl_keyfile=str(WORK / "k"), ssl_certfile=str(WORK / "c"), log_level="warning")).run, daemon=True).start()
print("ready", flush=True)
while smbd.poll() is None:
    time.sleep(1)
sys.exit("samba stopped")
