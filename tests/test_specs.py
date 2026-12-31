"""The System page: who sees it, and how a real machine's sensors are read."""
import os
import time

from test_core import add, app, owner  # noqa: F401

from kuraboshi.specs import Specs, tidy


def build(root, files):
    for path, content in files.items():
        p = root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(content) + "\n")


def machine(root):
    """Files as Linux shows them on a Ryzen 9 9950X3D with an MSI board."""
    cpu = "\n\n".join(f"processor\t: {i}\nmodel name\t: AMD Ryzen 9 9950X3D 16-Core Processor\nphysical id\t: 0\ncore id\t\t: {i % 16}" for i in range(32))
    hw = "sys/class/hwmon/hwmon"
    build(root, {
        "proc/cpuinfo": cpu, "proc/stat": "cpu  100 0 100 800 0 0 0 0 0 0", "proc/uptime": "7200.5 100.0", "proc/sys/kernel/osrelease": "6.17.0-1-generic",
        "proc/meminfo": "MemTotal: 65536000 kB\nMemFree: 1000 kB\nMemAvailable: 32768000 kB", "proc/spl/kstat/zfs/arcstats": "name type data\nsize 4 1048576000",
        "etc/os-release": 'NAME="Ubuntu"\nPRETTY_NAME="Ubuntu 24.04 LTS"', "sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq": 5752000, "sys/devices/system/cpu/cpu3/cpufreq/scaling_cur_freq": 5101000,
        "sys/class/dmi/id/board_vendor": "Micro-Star International Co., Ltd.", "sys/class/dmi/id/board_name": "MEG X870E GODLIKE MAX (MS-7E48)", "sys/class/dmi/id/bios_version": "1.A20", "sys/class/dmi/id/bios_date": "To be filled by O.E.M.",
        f"{hw}0/name": "nvme", f"{hw}0/temp1_input": 44850, f"{hw}0/temp1_label": "Composite", f"{hw}0/temp1_crit": 84850, f"{hw}0/temp2_input": 70850, f"{hw}0/temp2_label": "Sensor 1", f"{hw}0/device/model": "Samsung SSD 990 PRO 4TB   ",
        f"{hw}1/name": "k10temp", f"{hw}1/temp1_input": 61250, f"{hw}1/temp1_label": "Tctl", f"{hw}1/temp3_input": 58000, f"{hw}1/temp3_label": "Tccd1", f"{hw}1/temp4_input": 50000, f"{hw}1/temp4_label": "Tccd2",
        f"{hw}2/name": "spd5118", f"{hw}2/temp1_input": 41000, f"{hw}2/temp1_crit": 85000, f"{hw}3/name": "spd5118", f"{hw}3/temp1_input": 72000,
        f"{hw}4/name": "nct6687", f"{hw}4/temp1_input": 39000, f"{hw}4/temp1_label": "System", f"{hw}4/temp2_input": -61000, f"{hw}4/fan1_input": 1203, f"{hw}4/fan1_label": "CPU Fan", f"{hw}4/fan2_input": 0,
        f"{hw}5/name": "amdgpu", f"{hw}5/temp1_input": 47000, f"{hw}5/temp1_label": "edge", f"{hw}10/name": "hidpp_battery_0", f"{hw}10/temp1_input": 30000,
        "sys/class/net/lo/speed": 0, "sys/class/net/enp1s0/device/vendor": "0x1d6a", "sys/class/net/enp1s0/speed": 2500, "sys/class/net/enp1s0/operstate": "up",
        "sys/class/net/wlp2s0/device/vendor": "0x14c3", "sys/class/net/wlp2s0/operstate": "down", "sys/class/net/wlp2s0/wireless/x": "",
    })
    return Specs(root, memory=lambda: [{"size": 16 * 1024**3, "type": "DDR5", "speed": 6000, "slot": "DIMMA1", "maker": "Corsair"}])


def test_a_real_machine(tmp_path):
    s = machine(tmp_path).all()
    assert s["cpu"] == {"name": "AMD Ryzen 9 9950X3D", "cores": 16, "threads": 32, "max_ghz": 5.75}
    assert s["board"] == "Micro-Star International MEG X870E GODLIKE MAX (MS-7E48)" and s["bios"] == "1.A20"
    got = {t["name"]: (t["temp"], t["limit"], t["state"]) for t in s["temps"]}
    assert got == {"M.2 drive": (45, 84, "ok"), "Processor": (61, 95, "ok"), "Core group 1": (58, 95, "ok"), "Core group 2": (50, 95, "ok"),
                   "Memory 1": (41, 85, "ok"), "Memory 2": (72, 85, "warm"), "Motherboard, System": (39, 100, "ok"), "Graphics": (47, 105, "ok")}
    assert s["temps"][0]["detail"] == "Samsung SSD 990 PRO 4TB"
    assert s["fans"] == [{"name": "CPU Fan", "rpm": 1203}]
    assert [(n["port"], n["up"], n["mbit"], n["wifi"]) for n in s["network"]] == [("enp1s0", True, 2500, False), ("wlp2s0", False, None, True)]
    assert s["memory_use"]["cache"] == 1048576000 and s["memory_use"]["used"] == 32768000 * 1024 - 1048576000
    assert s["ghz"] == 5.1 and s["uptime"] == 7200.5 and s["memory"][0]["type"] == "DDR5"


def test_the_highest_is_remembered_and_load_is_measured(tmp_path):
    m = machine(tmp_path)
    assert m.all()["load"] is None
    build(tmp_path, {"sys/class/hwmon/hwmon1/temp1_input": 96000, "proc/stat": "cpu  175 0 125 900 0 0 0 0 0 0"})
    m.look()
    build(tmp_path, {"sys/class/hwmon/hwmon1/temp1_input": 60000})
    m.ticks = (m.ticks[0], time.monotonic() - 5)
    s = m.all()
    cpu = next(t for t in s["temps"] if t["name"] == "Processor")
    assert (cpu["temp"], cpu["highest"], cpu["state"]) == (60, 96, "ok") and s["load"] == 50


def test_a_machine_that_says_nothing(tmp_path):
    s = Specs(tmp_path, memory=lambda: 1 / 0).all()
    assert s["temps"] == s["fans"] == s["network"] == s["memory"] == [] and s["cpu"]["name"] == "Unknown processor"


def test_names():
    assert tidy("Intel(R) Core(TM) i7-3770 CPU @ 3.40GHz") == "Intel Core i7-3770"
    assert Specs._card_name("Broadcom / LSI", "SAS2308 PCI-Express Fusion-MPT SAS-2") == "Broadcom SAS2308 PCI-Express Fusion-MPT SAS-2"
    assert Specs._card_name("NVIDIA Corporation", "GB203 [GeForce RTX 5080]") == "NVIDIA GeForce RTX 5080"


def test_only_the_owner_and_admins_see_it(app, owner):  # noqa: F811
    assert owner.get("/api/specs").json()["cpu"]["cores"] == 16
    admin = add(app, owner, "Ann", "admin")
    assert admin.get("/api/specs").status_code == 200 and len(admin.get("/api/specs").json()["drives"]) == 4
    for name, level in (("Sam", "member"), ("Gus", "guest")):
        assert add(app, owner, name, level).get("/api/specs").status_code == 403
        assert owner.put("/api/levels", json={"perm": "system", "level": level, "on": True}).status_code == 400
    owner.put("/api/levels", json={"perm": "system", "level": "admin", "on": False})
    assert admin.get("/api/specs").status_code == 403


def test_memory_modules_from_the_motherboards_list(tmp_path, monkeypatch):
    import importlib.machinery
    import importlib.util
    import builtins
    here = os.path.join(os.path.dirname(__file__), "..", "installer", "kuraboshi-helper")
    spec = importlib.util.spec_from_loader("helper", importlib.machinery.SourceFileLoader("helper", here))
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)

    def module(size, wide=0):
        d = bytearray(0x28)
        d[0], d[1], d[0x10], d[0x12], d[0x17] = 17, 0x28, 1, 34, 2
        d[0x0C:0x0E], d[0x15:0x17], d[0x20:0x22] = size.to_bytes(2, "little"), (6000).to_bytes(2, "little"), (4800).to_bytes(2, "little")
        d[0x1C:0x20] = wide.to_bytes(4, "little")
        return bytes(d) + b"DIMMA2\0Corsair\0\0"
    table = b"\x01\x05\0\0\x01Board\0\0" + module(16384) + module(0) + module(0x7FFF, 49152) + b"\x7f\x04\0\0\0\0"
    (tmp_path / "DMI").write_bytes(table)
    real = builtins.open
    monkeypatch.setattr(builtins, "open", lambda p, *a, **k: real(tmp_path / "DMI" if "dmi/tables" in str(p) else p, *a, **k))
    monkeypatch.setattr(helper, "run", lambda *a, **k: "")
    assert [(m["size"] // 1024**3, m["type"], m["speed"], m["slot"], m["maker"]) for m in helper.memory()] == [(16, "DDR5", 4800, "DIMMA2", "Corsair"), (48, "DDR5", 4800, "DIMMA2", "Corsair")]
