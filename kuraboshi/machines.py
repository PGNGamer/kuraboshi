"""Virtual machines, for trying an operating system before it goes on a real PC.

A machine is a disk, a start-up kind (old BIOS, UEFI, or UEFI with Secure Boot)
and a disc image from one of the drives. installer/kuraboshi-machine runs it,
shut in with only its own folder. Its screen comes through a socket that this
passes on to the page.
"""
import errno
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

from .core import Problem

SCHEMA = """
create table if not exists machines(
  id integer primary key, name text not null, start text not null, cpus integer not null,
  memory integer not null, size integer not null, disk text not null, network integer not null default 1,
  iso_drive text, iso_path text, iso_as text not null default 'usb', iso_first integer not null default 1,
  created real not null);
create table if not exists machine_points(
  id integer primary key, machine_id integer not null, name text not null, at real not null);
"""
NAME = re.compile(r"^[^\x00-\x1f<>]{1,40}$")
STARTS = ("uefi", "secure", "bios")
IMAGES = (".iso", ".img")
FIRMWARE = Path("/usr/share/OVMF")
KEEP_FREE = 4


class Machines:
    def __init__(self, core, runner=None):
        self.core = core
        self.system = core.system
        core.con.executescript(SCHEMA)
        self.run_dir = Path("/run/kuraboshi-machines")
        self.at, self.now = 0, {}
        self.locks = {}
        self.games_memory = lambda: 0      # what game servers were promised
        self.host_cpus = os.cpu_count() or 1

    # ---- small helpers ----
    def dir(self, mid):
        if not self.system.ready():
            raise Problem("The storage isn't available, so machines can't be used.", 503)
        self.core.need_fast_ready()
        return self.core.store / "machines" / str(mid)

    def box(self, mid):
        return self.dir(mid) / "box"

    def _lock(self, mid):
        return self.locks.setdefault(mid, threading.RLock())

    def _rows(self, sql, *args):
        return [dict(r) for r in self.core.q(sql, *args)]

    def _get(self, mid):
        rows = self._rows("select * from machines where id=?", mid)
        if not rows:
            raise Problem("That machine is gone.", 404)
        return rows[0]

    def states(self, fresh=False):
        if fresh or time.monotonic() - self.at > 2:
            self.now, self.at = self.system.game("machines"), time.monotonic()
        return self.now

    def on(self, mid):
        return self.states().get(str(mid), {}).get("state") in ("active", "activating", "deactivating")

    def _need_off(self, mid):
        self.states(fresh=True)
        if self.on(mid):
            raise Problem("Turn the machine off first.", 409)

    def memory_in_use(self):
        now = self.states()
        return sum(r["memory"] for r in self._rows("select id, memory from machines") if now.get(str(r["id"]), {}).get("state") in ("active", "activating"))

    def memory_left(self):
        return max(0, int(self.system.memory_gb() - KEEP_FREE) - self.games_memory() - self.memory_in_use())

    # ---- what the page shows ----
    def images(self, user):
        """Disc images in the drives this person can open."""
        out = []
        for d in self.core.drives():
            if not self.core.access(user, d["key"]) or not self.core.can(user, "open") or not self.core.drive_here(d["key"]):
                continue
            root = self.core.drive_dir / d["key"]
            for folder, dirs, files in os.walk(root):
                rel = Path(folder).relative_to(root)
                dirs[:] = [] if len(rel.parts) >= 5 else [x for x in dirs if not x.startswith(".")]
                for f in files:
                    full = Path(folder) / f
                    if f.lower().endswith(IMAGES) and not full.is_symlink():
                        st = full.stat()
                        out.append({"drive": d["key"], "drive_name": d["name"], "path": (rel / f).as_posix(), "size": st.st_size, "at": st.st_mtime})
                if len(out) > 500:
                    break
        return sorted(out, key=lambda i: -i["at"])

    def view(self, m):
        s = self.states().get(str(m["id"]), {})
        state = "on" if s.get("state") in ("active", "activating") else "stopping" if s.get("state") == "deactivating" else "failed" if s.get("state") == "failed" else "off"
        box = self.box(m["id"])
        try:
            used = (box / "disk.qcow2").stat().st_blocks * 512
        except OSError:
            used = 0
        return {**{k: m[k] for k in ("id", "name", "start", "cpus", "memory", "size", "disk", "iso_drive", "iso_path", "iso_as")},
                "network": bool(m["network"]), "state": state, "used": used,
                "points": self._rows("select id, name, at from machine_points where machine_id=? order by at desc, id desc", m["id"])}

    def list(self):
        return {"machines": [self.view(m) for m in self._rows("select * from machines order by id")], "fast": os.path.exists("/dev/kvm"),
                "left": self.memory_left(), "cpus": self.host_cpus}

    # ---- making ----
    @staticmethod
    def _qemu_img(*args):
        done = subprocess.run(["qemu-img", *map(str, args)], capture_output=True, text=True, timeout=1800)
        if done.returncode:
            raise Problem("The machine's disk couldn't be changed: " + done.stderr.strip()[-200:], 500)

    def _check(self, user, b):
        name = (b.get("name") or "").strip()
        if not NAME.match(name):
            raise Problem("Give the machine a name of up to 40 characters.")
        if b.get("start") not in STARTS or b.get("disk") not in ("sata", "nvme") or b.get("iso_as") not in ("usb", "dvd"):
            raise Problem("Pick one of the choices listed.")
        if not 1 <= b.get("cpus", 0) <= self.host_cpus:
            raise Problem(f"This server has {self.host_cpus} processor threads.")
        if not 1 <= b.get("memory", 0) <= max(1, int(self.system.memory_gb() - KEEP_FREE)):
            raise Problem("That's more memory than the server can spare.")
        drive, path = b.get("iso_drive") or None, b.get("iso_path") or None
        if drive or path:
            self._image(user, drive, path)
        return {"name": name, "start": b["start"], "cpus": b["cpus"], "memory": b["memory"], "disk": "sata" if b["start"] == "bios" else b["disk"], "network": int(bool(b.get("network", True))),
                "iso_drive": drive, "iso_path": path, "iso_as": b["iso_as"]}

    def _image(self, user, drive, path):
        if user is not None and self.core.access(user, drive or "") == 0:
            raise Problem("You can't open that drive.", 403)
        self.core.need_drive(drive)
        full = self.core._find(self.core.drive_dir / drive, path or "")
        if not full.name.lower().endswith(IMAGES) or full.is_symlink() or not full.is_file():
            raise Problem("That disc image is gone. Pick another one.", 404)
        return full

    def create(self, user, b):
        clean = self._check(user, b)
        size = b.get("size", 0)
        if not 1 <= size <= 2000:
            raise Problem("The disk can be 1 to 2000 GB.")
        base = self.dir(0).parent
        cols = list(clean)
        mid = self.core.x(f"insert into machines({','.join(cols)},size,created) values({','.join('?' * len(cols))},?,?)", *clean.values(), size, time.time()).lastrowid
        try:
            box = base / str(mid) / "box"
            box.mkdir(parents=True, exist_ok=True)
            os.chmod(box, 0o2770)
            self._fresh(self._get(mid))
        except (Problem, OSError):
            shutil.rmtree(base / str(mid), ignore_errors=True)
            self.core.x("delete from machines where id=?", mid)
            raise
        self.core.log("machines", f"{user['name']} made the machine {clean['name']}.")
        return self.view(self._get(mid))

    def _fresh(self, m):
        """An empty disk and new firmware settings, like a PC out of the box."""
        box = self.box(m["id"])
        (box / "disk.qcow2").unlink(missing_ok=True)
        self._qemu_img("create", "-q", "-f", "qcow2", box / "disk.qcow2", f"{m['size']}G")
        os.chmod(box / "disk.qcow2", 0o660)
        self._firmware(m)

    def _firmware(self, m):
        target = self.box(m["id"]) / "firmware.fd"
        target.unlink(missing_ok=True)
        if m["start"] != "bios":
            shutil.copyfile(FIRMWARE / ("OVMF_VARS_4M.ms.fd" if m["start"] == "secure" else "OVMF_VARS_4M.fd"), target)
            os.chmod(target, 0o660)

    def change(self, user, mid, b):
        m = self._get(mid)
        with self._lock(mid):
            self._need_off(mid)
            clean = self._check(user, b)
            self.core.x(f"update machines set {','.join(k + '=?' for k in clean)} where id=?", *clean.values(), mid)
            if clean["start"] != m["start"]:
                self._firmware(self._get(mid))
        return self.view(self._get(mid))

    def empty(self, user, mid):
        """Start over with an empty disk, to try the install again."""
        m = self._get(mid)
        with self._lock(mid):
            self._need_off(mid)
            for p in self._rows("select id from machine_points where machine_id=?", mid):
                (self.box(mid) / f"firmware-{p['id']}.fd").unlink(missing_ok=True)
            self.core.x("delete from machine_points where machine_id=?", mid)
            self._fresh(m)
        self.core.log("machines", f"{user['name']} emptied the disk of {m['name']}.")
        return self.view(m)

    def remove(self, user, mid):
        m = self._get(mid)
        with self._lock(mid):
            self.system.game("machine-forget", mid)
            self.core.x("delete from machine_points where machine_id=?", mid)
            self.core.x("delete from machines where id=?", mid)
            self.states(fresh=True)
        self.core.log("machines", f"{user['name']} deleted the machine {m['name']}.")

    # ---- running ----
    def power(self, user, mid, action):
        m = self._get(mid)
        with self._lock(mid):
            if action in ("on", "image"):
                if action == "image" and not m["iso_drive"]:
                    raise Problem("Pick a disc image first.")
                if self.on(mid):
                    return self.view(m)
                if m["memory"] > self.memory_left():
                    raise Problem(f"Only {self.memory_left()} GB of memory is free right now. Turn something off, or give this machine less.", 409)
                self._put_image(m)
                image = action == "image" or self._old_and_empty(m)
                setup = self.dir(mid) / "setup.json"
                setup.write_text(json.dumps({"cpus": m["cpus"], "memory": m["memory"], "start": m["start"], "disk": m["disk"], "network": bool(m["network"]),
                                             "iso_as": m["iso_as"], "iso_first": image}))
                os.chmod(setup, 0o644)
                self.system.game("machine-start", mid, m["memory"])
                if image:
                    self._image_order(mid, 3)           # from the next restart on, its own disk comes first
            elif action == "off":
                self.system.game("machine-off", mid)          # presses the power button
            elif action == "cut":
                self.system.game("machine-kill", mid)
            elif action == "reset":
                if m["start"] == "bios" and m["iso_drive"]:
                    self._image_order(mid, 0 if self._old_and_empty(m) else 3)
                self.control(mid, "system_reset")
            else:
                raise Problem("That isn't something a machine does.")
            self.states(fresh=True)
        return self.view(m)

    def _old_and_empty(self, m):
        """An old BIOS only ever tries one disk, so it never gets to a USB stick behind an empty
        one. Newer PCs do. Says whether nothing that starts is on the disk yet."""
        if m["start"] != "bios" or not m["iso_drive"]:
            return False
        first = self.box(m["id"]) / f"first-{secrets.token_hex(4)}"
        try:
            self._qemu_img("dd", "-U", "-f", "qcow2", "-O", "raw", "bs=512", "count=1", f"if={self.box(m['id']) / 'disk.qcow2'}", f"of={first}")
            return first.read_bytes()[510:512] != b"\x55\xaa"
        finally:
            first.unlink(missing_ok=True)

    def _image_order(self, mid, place):
        """Where the image stands from the machine's next restart on. Its disk is 1 or 2."""
        for _ in range(40):
            try:
                return self.control(mid, "qom-set", path="/machine/peripheral/image", property="bootindex", value=place)
            except Problem:
                time.sleep(0.25)            # its controls aren't there in the first moment

    def _put_image(self, m):
        """Give it the image as it is now, so a new build of the same file is used by itself."""
        target = self.box(m["id"]) / "start.iso"
        if not m["iso_drive"]:
            target.unlink(missing_ok=True)
            return
        source = self._image(None, m["iso_drive"], m["iso_path"])
        part = target.with_name("start.part")
        part.unlink(missing_ok=True)
        try:
            os.link(source, part, follow_symlinks=False)       # takes no extra room
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
            # Machines are on another drive. Copy it, unless this very build is there already.
            a = source.stat()
            b = target.stat() if target.is_file() and not target.is_symlink() else None
            if b and (a.st_size, a.st_mtime_ns) == (b.st_size, b.st_mtime_ns):
                return
            shutil.copy2(source, part)
        target.unlink(missing_ok=True)
        os.rename(part, target)

    def control(self, mid, name, **arguments):
        """Say one thing to the running machine and get its answer."""
        with self._lock(mid):
            try:
                with socket.socket(socket.AF_UNIX) as s:
                    s.settimeout(8)
                    s.connect(str(self.run_dir / str(mid) / "control"))
                    with s.makefile("rwb") as f:
                        f.readline()
                        for step in ({"execute": "qmp_capabilities"}, {"execute": name, "arguments": arguments}):
                            f.write(json.dumps(step).encode() + b"\n")
                            f.flush()
                            while True:
                                answer = json.loads(f.readline() or b"{}")
                                if "event" not in answer:
                                    break
                        if "error" in answer or not answer:
                            raise Problem("The machine didn't accept that.", 502)
                        return answer.get("return")
            except (OSError, ValueError):
                raise Problem("The machine isn't on.", 409)

    def picture(self, mid):
        self._get(mid)
        name = f"picture-{secrets.token_hex(4)}.png"
        path = self.box(mid) / name
        try:
            self.control(mid, "screendump", filename=f"/vm/{name}", format="png")
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as f:
                return f.read(20_000_000)
        except OSError:
            raise Problem("There's no picture right now.", 409)
        finally:
            path.unlink(missing_ok=True)

    # ---- checkpoints ----
    def point(self, user, mid, name):
        self._get(mid)
        name = (name or "").strip() or time.strftime("%b %d, %H:%M")
        if not NAME.match(name):
            raise Problem("Give the checkpoint a name of up to 40 characters.")
        with self._lock(mid):
            self._need_off(mid)
            if self.core.q("select count(*) n from machine_points where machine_id=?", mid)[0]["n"] >= 30:
                raise Problem("That's the limit of 30 checkpoints. Delete one first.", 409)
            pid = self.core.x("insert into machine_points(machine_id,name,at) values(?,?,?)", mid, name, time.time()).lastrowid
            box = self.box(mid)
            try:
                self._qemu_img("snapshot", "-c", f"p{pid}", box / "disk.qcow2")
                if (box / "firmware.fd").exists():
                    shutil.copyfile(box / "firmware.fd", box / f"firmware-{pid}.fd")
            except (Problem, OSError):
                self.core.x("delete from machine_points where id=?", pid)
                raise
        return self.view(self._get(mid))

    def _point(self, mid, pid):
        rows = self._rows("select * from machine_points where id=? and machine_id=?", pid, mid)
        if not rows:
            raise Problem("That checkpoint is gone.", 404)
        return rows[0]

    def go_back(self, user, mid, pid):
        self._get(mid), self._point(mid, pid)
        with self._lock(mid):
            self._need_off(mid)
            box = self.box(mid)
            self._qemu_img("snapshot", "-a", f"p{pid}", box / "disk.qcow2")
            if (box / f"firmware-{pid}.fd").exists() and (box / "firmware.fd").exists():
                shutil.copyfile(box / f"firmware-{pid}.fd", box / "firmware.fd")
        return self.view(self._get(mid))

    def drop_point(self, user, mid, pid):
        self._get(mid), self._point(mid, pid)
        with self._lock(mid):
            self._need_off(mid)
            self._qemu_img("snapshot", "-d", f"p{pid}", self.box(mid) / "disk.qcow2")
            (self.box(mid) / f"firmware-{pid}.fd").unlink(missing_ok=True)
            self.core.x("delete from machine_points where id=?", pid)
        return self.view(self._get(mid))
