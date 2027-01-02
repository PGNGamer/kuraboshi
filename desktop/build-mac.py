#!/usr/bin/env python3
"""Makes the Mac app, for Intel and for Apple's own chips, on any Linux PC:

  ./desktop/build-mac.py OUTPUT-FOLDER [x64] [arm64]

It is Electron (the browser part) with desktop/app in it. It is signed without an Apple
account, so a Mac asks before it opens the app for the first time.
"""
import hashlib
import json
import os
import plistlib
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ELECTRON = "45.8.3"
SUMS = {"x64": "f95e531c5e2c6ecc4f867b9b8f3e5d636115e4f4cd55b34acc74ff43e6119a5b", "arm64": "84f1ec67f762bcdefc201c230cbbf289259e9e095ff7327094f6a3c9776a9cb2"}
SIGNER = "apple-codesign-0.29.0-x86_64-unknown-linux-musl"
SIGNER_SUM = "dbe85cedd8ee4217b64e9a0e4c2aef92ab8bcaaa41f20bde99781ff02e600002"
NAMES = {"x64": "Kuraboshi-Mac-Intel.zip", "arm64": "Kuraboshi-Mac-Apple.zip"}
keep = Path(os.environ.get("KURA_DOWNLOADS") or Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "kuraboshi-desktop")
version = os.environ.get("DESKTOP_VERSION") or (HERE / "VERSION").read_text().strip()


def fetch(url, name, wanted):
    """Only ever exactly this file."""
    at = keep / name
    right = lambda: at.exists() and hashlib.sha256(at.read_bytes()).hexdigest() == wanted
    if not right():
        keep.mkdir(parents=True, exist_ok=True)
        subprocess.run(["curl", "-fsSL", "--retry", "4", "-o", str(at), url], check=True)
        if not right():
            sys.exit(f"{name} is not the file it should be")
    return at


def unpack(file, to):
    with zipfile.ZipFile(file) as z:
        for i in z.infolist():
            mode = i.external_attr >> 16
            if stat.S_ISLNK(mode):
                at = to / i.filename
                at.parent.mkdir(parents=True, exist_ok=True)
                at.symlink_to(z.read(i).decode())
            else:
                at = Path(z.extract(i, to))
                if not i.is_dir():
                    at.chmod(0o755 if mode & 0o100 else 0o644)


def pack(app, file):
    with zipfile.ZipFile(file, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for at in [app, *sorted(app.rglob("*"))]:
            i = zipfile.ZipInfo(str(at.relative_to(app.parent)) + ("/" if at.is_dir() and not at.is_symlink() else ""), (2026, 1, 1, 0, 0, 0))
            i.create_system, i.compress_type = 3, zipfile.ZIP_DEFLATED
            i.external_attr = at.lstat().st_mode << 16 | (0x10 if i.is_dir() else 0)
            z.writestr(i, b"" if i.is_dir() else os.readlink(at).encode() if at.is_symlink() else at.read_bytes())


def change(file, **to):
    info = plistlib.loads(file.read_bytes())
    for k, v in to.items():
        info[k] = v
    for k in [k for k in info if k.endswith("UsageDescription") and k not in to or k == "ElectronAsarIntegrity"]:
        del info[k]           # the camera and so on, which this app never uses
    file.write_bytes(plistlib.dumps(info))


def build(chip, out, signer):
    zipped = fetch(f"https://github.com/electron/electron/releases/download/v{ELECTRON}/electron-v{ELECTRON}-darwin-{chip}.zip", f"electron-{ELECTRON}-mac-{chip}.zip", SUMS[chip])
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        unpack(zipped, t)
        app = t / "Kuraboshi.app"
        (t / "Electron.app").rename(app)
        inside = app / "Contents"
        (inside / "MacOS/Electron").rename(inside / "MacOS/Kuraboshi")
        change(inside / "Info.plist", CFBundleName="Kuraboshi", CFBundleDisplayName="Kuraboshi", CFBundleExecutable="Kuraboshi", CFBundleIdentifier="com.nokaze.kuraboshi", CFBundleIconFile="kuraboshi.icns",
               CFBundleShortVersionString=version, CFBundleVersion=version, LSApplicationCategoryType="public.app-category.utilities", NSHumanReadableCopyright="Nokaze",
               NSLocalNetworkUsageDescription="Kuraboshi connects to your server on your home network.", NSNetworkVolumesUsageDescription="Kuraboshi connects your server's drives.")
        for old in list((inside / "Frameworks").glob("Electron Helper*.app")):
            name = old.name[:-4].replace("Electron", "Kuraboshi")
            kind = name.partition("(")[2].rstrip(")")
            new = old.rename(old.with_name(name + ".app"))
            (new / "Contents/MacOS" / old.name[:-4]).rename(new / "Contents/MacOS" / name)
            change(new / "Contents/Info.plist", CFBundleName=name, CFBundleDisplayName=name, CFBundleExecutable=name, CFBundleIdentifier="com.nokaze.kuraboshi.helper" + ("." + kind if kind else ""))
        for words in (inside / "Frameworks/Electron Framework.framework/Versions/A/Resources").glob("*.lproj"):
            if words.name != "en.lproj":
                shutil.rmtree(words)
        r = inside / "Resources"
        for old in [*r.glob("*.lproj"), r / "default_app.asar", r / "electron.icns"]:
            shutil.rmtree(old) if old.is_dir() else old.unlink(missing_ok=True)
        (r / "en.lproj").mkdir()
        shutil.copy(HERE / "mac/kuraboshi.icns", r)
        shutil.copy(t / "LICENSE", r / "LICENSE.electron.txt")
        shutil.copy(t / "LICENSES.chromium.html", r)
        code = r / "app"
        code.mkdir()
        web = HERE.parent / "kuraboshi/web"
        for f in [*(HERE / "app").iterdir(), *(web / "fonts").glob("*.woff2")]:
            if f.name not in ("drives-service", "setup.sh", "drives-linux.js"):
                shutil.copyfile(f, code / f.name)
        shutil.copyfile(web / "icon-512.png", code / "icon.png")
        (code / "package.json").write_text(json.dumps({"name": "kuraboshi", "productName": "Kuraboshi", "version": version, "main": "main.js"}))
        # Apple's chips only run what is signed, even if it is by nobody in particular
        done = subprocess.run([signer, "sign", str(app)], capture_output=True, text=True)
        if done.returncode:
            sys.exit(done.stdout + done.stderr)
        file = out / NAMES[chip]
        file.unlink(missing_ok=True)
        pack(app, file)
    (out / f"mac-{chip}.json").write_text(json.dumps({"version": version, "file": file.name, "sha256": hashlib.sha256(file.read_bytes()).hexdigest()}) + "\n")
    print(f"{file.name}: version {version}, {file.stat().st_size / 1e6:.0f} MB")


def main():
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    tar = fetch(f"https://github.com/indygreg/apple-platform-rs/releases/download/apple-codesign%2F0.29.0/{SIGNER}.tar.gz", SIGNER + ".tar.gz", SIGNER_SUM)
    with tempfile.TemporaryDirectory() as t:
        with tarfile.open(tar) as z:
            z.extract(f"{SIGNER}/rcodesign", t, filter="data")
        for chip in sys.argv[2:] or list(SUMS):
            build(chip, out, f"{t}/{SIGNER}/rcodesign")


main()
