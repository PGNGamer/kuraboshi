#!/bin/bash
# Makes the Linux app, one file that runs on any 64-bit PC: ./desktop/build-linux.sh OUTPUT-FOLDER
# It is Electron (the browser part) with desktop/app in it, packed as an AppImage.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); out=$(mkdir -p "$1" && cd "$1" && pwd); version=${DESKTOP_VERSION:-$(tr -d '[:space:]' < "$here/VERSION")}
electron=45.8.3 electron_sum=274b637d90afc70e027efac2423161769b4ccc953c3af248d0287af6e6fe5d4c
runtime=20251108 runtime_sum=2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d
keep=${KURA_DOWNLOADS:-${XDG_CACHE_HOME:-$HOME/.cache}/kuraboshi-desktop}; mkdir -p "$keep"
fetch() {        # address, name, checksum: only ever exactly this file
	echo "$3  $keep/$2" | sha256sum -c --status 2>/dev/null || curl -fsSL --retry 4 -o "$keep/$2" "$1"
	echo "$3  $keep/$2" | sha256sum -c --quiet
}
fetch "https://github.com/electron/electron/releases/download/v$electron/electron-v$electron-linux-x64.zip" "electron-$electron.zip" "$electron_sum"
fetch "https://github.com/AppImage/type2-runtime/releases/download/$runtime/runtime-x86_64" "runtime-$runtime" "$runtime_sum"

t=$(mktemp -d); trap 'rm -rf "$t"' EXIT
python3 - "$keep/electron-$electron.zip" "$t/app" <<'P'
import os, sys, zipfile
with zipfile.ZipFile(sys.argv[1]) as z:
    for i in z.infolist():
        at = z.extract(i, sys.argv[2])
        if not i.is_dir():
            os.chmod(at, (i.external_attr >> 16) & 0o755 or 0o644)
P
mv "$t/app/electron" "$t/app/kuraboshi"
rm -rf "$t/app/resources/default_app.asar" "$t/app/chrome-sandbox"
find "$t/app/locales" -type f ! -name 'en-US*' -delete
mkdir "$t/app/resources/app"
cp "$here/app/"* "$t/app/resources/app/"; rm "$t/app/resources/app/"{drives-mac.js,menubarTemplate*}
cp "$here/../kuraboshi/web/fonts/"*.woff2 "$t/app/resources/app/"
cp "$here/../kuraboshi/web/icon-512.png" "$t/app/resources/app/icon.png"
echo "{\"name\": \"kuraboshi\", \"productName\": \"Kuraboshi\", \"version\": \"$version\", \"main\": \"main.js\"}" > "$t/app/resources/app/package.json"
cp "$here/../kuraboshi/web/icon-512.png" "$t/app/kuraboshi.png"
ln -s kuraboshi.png "$t/app/.DirIcon"
printf '[Desktop Entry]\nType=Application\nName=Kuraboshi\nExec=kuraboshi\nIcon=kuraboshi\nCategories=Network;FileTransfer;\nX-AppImage-Version=%s\n' "$version" > "$t/app/kuraboshi.desktop"
cat > "$t/app/AppRun" <<'R'
#!/bin/sh
# The browser part shuts its pages in with a feature that some systems, such as Ubuntu, keep
# from programs they don't know. There it runs without, as the README says. It only ever shows your
# own server: every other address opens in your browser.
at=$(dirname "$(readlink -f "$0")")
if unshare -Ur true 2>/dev/null; then exec "$at/kuraboshi" "$@"; else exec "$at/kuraboshi" --no-sandbox "$@"; fi
R
chmod 755 "$t/app/AppRun"
find "$t/app" -type d -exec chmod 755 {} +
mksquashfs "$t/app" "$t/fs" -root-owned -noappend -quiet -no-progress -comp zstd -Xcompression-level 19 -b 256K -mkfs-time 0 -all-time 0
file=Kuraboshi-Linux.AppImage
cat "$keep/runtime-$runtime" "$t/fs" > "$out/$file"
chmod 755 "$out/$file"
printf '{"version": "%s", "file": "%s", "sha256": "%s"}\n' "$version" "$file" "$(sha256sum "$out/$file" | cut -d' ' -f1)" > "$out/linux.json"
ls -la "$out/$file"; cat "$out/linux.json"
