#!/bin/bash
# Makes the update package: ./installer/package.sh VERSION OUTPUT-FOLDER [NOTES]
set -euo pipefail
version=$1; out=$2; notes=${3:-}
code=$(dirname "$(cd "$(dirname "$0")" && pwd)")
t=$(mktemp -d); trap 'rm -rf "$t"' EXIT
mkdir -p "$out" "$t/system/bin" "$t/system/units"
cp -r "$code/kuraboshi" "$t/"
find "$t" -name __pycache__ -prune -exec rm -rf {} +
echo "$version" > "$t/kuraboshi/version.txt"
[ "${ANDROID_APP:-}" != yes ] || touch "$t/kuraboshi/android"      # this release has the Android app
cp "$code/installer/kuraboshi-helper" "$code/installer/kuraboshi-update" "$code/installer/files/kuraboshi-cert" "$code/installer/files/kuraboshi-screen" "$code/installer/kuraboshi-remote" "$code/installer/kuraboshi-game" "$code/installer/kuraboshi-check" "$code/installer/kuraboshi-fast" "$code/installer/kuraboshi-machine" "$code/installer/kuraboshi-site" "$code/installer/files/kuraboshi-gate" "$t/system/bin/"
cp "$code/installer/files/"kuraboshi*.service "$code/installer/files/"kuraboshi*.timer "$t/system/units/"
file=kuraboshi-$version.tar.gz
tar -C "$t" --sort=name --owner=0 --group=0 --numeric-owner -czf "$out/$file" kuraboshi system
NOTES=$notes python3 - "$version" "$out/$file" > "$out/update.json" <<'P'
import hashlib, json, os, sys
data = open(sys.argv[2], "rb").read()
print(json.dumps({"version": sys.argv[1], "file": os.path.basename(sys.argv[2]), "sha256": hashlib.sha256(data).hexdigest(), "notes": os.environ["NOTES"]}, indent=1))
P
cp "$code/installer/kuraboshi-update" "$out/kuraboshi-update"
