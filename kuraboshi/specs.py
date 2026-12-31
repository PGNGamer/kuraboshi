"""What this server is made of, and how warm and busy each part is.

Read straight from Linux (/proc and /sys), so it needs no full rights. Only the
memory modules are looked up by the helper, since Linux keeps those to root.
"""
import os
import re
import subprocess
import threading
import time
from pathlib import Path

# Sensor chips by the name Linux gives them: what people call the part, and where
# it gets warm and too hot when the part doesn't say so itself.
CHIPS = {
    "k10temp": ("Processor", 85, 95), "zenpower": ("Processor", 85, 95), "coretemp": ("Processor", 85, 100),
    "amdgpu": ("Graphics", 90, 105), "nouveau": ("Graphics", 85, 100), "xe": ("Graphics", 90, 105), "i915": ("Graphics", 90, 105),
    "spd5118": ("Memory", 70, 85), "jc42": ("Memory", 70, 85), "nvme": ("M.2 drive", 70, 80),
    "iwlwifi": ("Wi-Fi", 90, 105), "mt79": ("Wi-Fi", 90, 105), "ath1": ("Wi-Fi", 90, 105), "rtw": ("Wi-Fi", 90, 105),
}
BOARD = ("nct", "it8", "w83", "f718", "asus", "gigabyte", "acpitz", "pch")
JUNK = re.compile(r"to be filled|default string|system product|o\.e\.m|not (specified|applicable)|^unknown$", re.I)


def text(path):
    try:
        return Path(path).read_text(errors="replace").strip()
    except OSError:
        return ""


def number(path):
    try:
        return int(text(path))
    except ValueError:
        return None


def tidy(name):
    name = re.sub(r"\((R|TM|C)\)|\bCPU\b|\bProcessor\b|\d+-Core|with Radeon Graphics|@.*|\bCorporation\b|\bCo\., Ltd\.?|\bInc\b\.?|\bTechnology\b", " ", name or "", flags=re.I)
    name = re.sub(r"\s+", " ", name).strip(" ,")
    return "" if JUNK.search(name) else name


class Specs:
    def __init__(self, root="/", memory=None):
        self.root = Path(root)
        self.memory = memory or (lambda: [])
        self.lock = threading.Lock()
        self.known = None
        self.ticks = None
        self.busy = None
        self.highest = {}

    def at(self, *parts):
        return self.root.joinpath(*parts)

    # ---- what doesn't change while it runs ----
    def parts(self):
        with self.lock:
            if self.known is None:
                self.known = self._parts()
            return self.known

    def _parts(self):
        dmi = lambda name: tidy(text(self.at("sys/class/dmi/id", name)))
        cpu = text(self.at("proc/cpuinfo"))
        field = lambda name: (re.search(rf"^{name}\s*:\s*(.+)$", cpu, re.M) or ["", ""])[1]
        cores = {tuple(re.findall(r"^(?:physical id|core id)\s*:\s*(\d+)", block, re.M)) for block in cpu.split("\n\n") if "core id" in block}
        threads = len(re.findall(r"^processor\s*:", cpu, re.M))
        top = number(self.at("sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq"))
        try:
            modules = self.memory()
        except Exception as exc:        # the rest is still worth showing
            print(f"The memory modules couldn't be read: {exc}", flush=True)
            modules = []
        cards, network = self._cards()
        release = dict(re.findall(r'^(\w+)="?([^"\n]*)"?$', text(self.at("etc/os-release")), re.M))
        return {
            "cpu": {"name": tidy(field("model name")) or "Unknown processor", "cores": len(cores) or threads, "threads": threads, "max_ghz": round(top / 1e6, 2) if top else None},
            "memory": modules,
            "board": " ".join(x for x in (dmi("board_vendor"), dmi("board_name")) if x), "bios": " ".join(x for x in (dmi("bios_version"), dmi("bios_date") and "from " + dmi("bios_date")) if x),
            "graphics": cards["graphics"], "controllers": cards["controllers"], "network": network,
            "system": release.get("PRETTY_NAME", ""), "kernel": text(self.at("proc/sys/kernel/osrelease")),
        }

    def _pci(self):
        try:
            out = subprocess.run(["lspci", "-mm", "-D"], capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.TimeoutExpired):
            out = ""
        found = {}
        for line in out.splitlines():
            slot, _, rest = line.partition(" ")
            fields = re.findall(r'"([^"]*)"', rest)
            if len(fields) >= 3:
                found[slot] = (fields[0], self._card_name(fields[1], fields[2]))
        return found

    @staticmethod
    def _card_name(maker, name):
        maker = {"Advanced Micro Devices, Inc. [AMD/ATI]": "AMD", "Advanced Micro Devices, Inc. [AMD]": "AMD", "NVIDIA Corporation": "NVIDIA", "Broadcom / LSI": "Broadcom"}.get(maker, tidy(maker))
        nice = re.findall(r"\[([^\]]{4,})\]", name)       # the name on the box is in brackets, behind the chip's own
        return tidy(f"{maker} {nice[-1] if nice else name}")

    def _cards(self):
        pci = self._pci()
        out = {"graphics": [], "controllers": []}
        for kind, name in pci.values():
            if re.search(r"VGA|3D controller|Display", kind):
                out["graphics"].append(name)
            elif re.search(r"Serial Attached SCSI|RAID", kind):
                out["controllers"].append(name)
        network = []
        for port in sorted(self._list("sys/class/net")):
            device = port / "device"
            if device.exists():
                slot = os.path.basename(os.path.realpath(device))
                network.append({"port": port.name, "name": pci.get(slot, ("", ""))[1], "wifi": (port / "wireless").exists()})
        return out, network

    def _list(self, *parts):
        try:
            return list(self.at(*parts).iterdir())
        except OSError:
            return []

    # ---- what does ----
    def sensors(self):
        """Every temperature and fan Linux can read, by part."""
        temps, fans = [], []
        for chip in sorted(self._list("sys/class/hwmon"), key=lambda p: (len(p.name), p.name)):
            kind = text(chip / "name")
            part, warm, hot = next((v for k, v in CHIPS.items() if kind.startswith(k)), (None, None, None))
            where = "wifi" if part == "Wi-Fi" else ""
            if part is None and kind.startswith(BOARD):
                part, warm, hot = "Motherboard", 80, 100
            elif part is None and not re.search(r"drivetemp|bat|usb", kind) and (chip / "device" / "net").exists():
                part, warm, hot = "Network port", 90, 105
            readings = []
            for file in sorted(chip.glob("temp*_input"), key=lambda p: int(re.sub(r"\D", "", p.name))):
                value = number(file)
                if part is None or value is None or not 1000 <= value <= 125000:      # sensors that aren't connected report nonsense
                    continue
                n = file.name[:-6]
                label = text(chip / f"{n}_label")
                said = number(chip / f"{n}_crit")
                limit = said // 1000 if said and 60000 <= said <= 125000 else hot
                readings.append({"label": label, "temp": round(value / 1000), "limit": limit, "warm": min(warm, limit - 5)})
            if part == "Motherboard":       # many boards leave most of these unconnected or unnamed
                readings = readings[:6]
            for r in self._pick(part, readings):
                temps.append({"part": part, "chip": f"{chip.name}/{kind}{where}", "m2": self._drive_of(chip) if part == "M.2 drive" else None, **r})
            for file in sorted(chip.glob("fan*_input"), key=lambda p: int(re.sub(r"\D", "", p.name))):
                rpm = number(file)
                if rpm:
                    label = text(chip / f"{file.name[:-6]}_label")
                    fans.append({"name": label or ("Graphics fan" if part == "Graphics" else f"Fan {len(fans) + 1}"), "rpm": rpm})
        self._name(temps)
        return temps, fans

    @staticmethod
    def _pick(part, readings):
        """One number for the whole part first. Processors also have one for each group of cores."""
        if part == "Processor":
            whole = next((r for r in readings if re.search(r"Tctl|Tdie|Package", r["label"])), None)
            groups = [r for r in readings if r["label"].startswith("Tccd")]
            for r in groups:
                r["sub"] = "Core group " + r["label"][4:]
            return ([whole] if whole else readings[:1]) + groups
        if part == "Graphics":
            names = {"edge": None, "junction": "Hottest spot", "mem": "Memory"}
            for r in readings:
                r["sub"] = names.get(r["label"])
            return readings
        if part == "Motherboard":
            for r in readings:
                r["sub"] = r["label"] or None
            return readings
        return readings[:1]     # drives list each inner sensor too, but the first is the drive's own answer

    def _drive_of(self, chip):
        model = text(chip / "device" / "model")
        return model or None

    def _name(self, temps):
        count = {}
        for t in temps:
            if not t.get("sub"):
                count[t["part"]] = count.get(t["part"], 0) + 1
        seen = {}
        for t in temps:
            name = t["part"]
            if t.get("sub"):
                name = t["sub"] if t["part"] == "Processor" else f"{t['part']}, {t['sub'][0].lower() + t['sub'][1:] if t['part'] == 'Graphics' else t['sub']}"
            elif count[name] > 1:
                seen[name] = seen.get(name, 0) + 1
                name += f" {seen[name]}"
            t["name"] = name
            t["state"] = "hot" if t["temp"] >= t["limit"] else "warm" if t["temp"] >= t["warm"] else "ok"
            t["detail"] = t.pop("m2") or ""
            for key in ("label", "sub", "part", "warm"):
                t.pop(key, None)

    def look(self):
        """Called regularly, so the highest temperature is known even when nobody watched."""
        temps, fans = self.sensors()
        now = time.time()
        with self.lock:
            for t in temps:
                key = t.pop("chip") + t["name"]
                if key not in self.highest or t["temp"] > self.highest[key][0]:
                    self.highest[key] = (t["temp"], now)
                t["highest"], t["highest_at"] = self.highest[key]
        return temps, fans

    def load(self):
        """How busy the processor is, in percent, since the last time this was asked."""
        now = [int(x) for x in (text(self.at("proc/stat")).split("\n")[0].split()[1:9] or [0] * 8)]
        with self.lock:
            before, at = self.ticks or (None, 0)
            if before and time.monotonic() - at < 0.8:        # two people looking at once get the same answer
                return self.busy
            self.ticks = (now, time.monotonic())
            if before:
                spent, idle = sum(now) - sum(before), now[3] + now[4] - before[3] - before[4]
                self.busy = round(100 * (spent - idle) / spent) if spent > 0 else self.busy
            return self.busy

    def clock(self):
        speeds = [s for p in self._list("sys/devices/system/cpu") if re.fullmatch(r"cpu\d+", p.name) and (s := number(p / "cpufreq/scaling_cur_freq"))]
        return round(max(speeds) / 1e6, 2) if speeds else None

    def now(self):
        temps, fans = self.look()
        mem = dict(re.findall(r"^(\w+):\s+(\d+)", text(self.at("proc/meminfo")), re.M))
        total, free = int(mem.get("MemTotal", 0)) * 1024, int(mem.get("MemAvailable", 0)) * 1024
        # Memory the storage uses to go faster is given back when something needs it.
        arc = re.search(r"^size\s+\d+\s+(\d+)", text(self.at("proc/spl/kstat/zfs/arcstats")), re.M)
        cache = min(int(arc[1]) if arc else 0, max(0, total - free))
        ports = []
        for port in self.parts()["network"]:
            at = self.at("sys/class/net", port["port"])
            speed = number(at / "speed")
            up = text(at / "operstate") == "up"
            ports.append({**port, "up": up, "mbit": speed if up and speed and speed > 0 else None})
        return {
            "temps": temps, "fans": fans, "load": self.load(), "ghz": self.clock(),
            "memory": {"total": total, "used": total - free - cache, "cache": cache},
            "uptime": float((text(self.at("proc/uptime")).split() or [0])[0]), "network": ports,
        }

    def all(self):
        return {**self.parts(), **{("memory_use" if k == "memory" else k): v for k, v in self.now().items()}}
