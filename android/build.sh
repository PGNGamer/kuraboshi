#!/bin/bash
# Builds the Android app with nothing but Android's own tools: ./android/build.sh OUTPUT.apk
# Also writes android.json beside it, which tells installed apps about this version.
# Signed with KEYSTORE and KEYSTORE_PASSWORD (releases use the ANDROID_KEY secret), or with a throwaway key when those aren't set.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); out=$(realpath -m "$1")
sdk=${ANDROID_HOME:?Needs the Android SDK}
tools=$sdk/build-tools/$(ls "$sdk/build-tools" | grep -E '^3[5-9][0-9.]*$' | sort -V | tail -1); jar=$sdk/platforms/android-35/android.jar
version=${APP_VERSION:-$(tr -d '[:space:]' < "$here/VERSION")}; IFS=. read -r a b c <<< "$version"
w=$(mktemp -d); trap 'rm -rf "$w"' EXIT
mkdir -p "$w/classes" "$w/dex" "$(dirname "$out")"
[ -f "$jar" ] || yes | "$sdk/cmdline-tools/latest/bin/sdkmanager" "platforms;android-35" > /dev/null || [ -f "$jar" ]
cp -r "$here/res" "$w/res"
if [ -n "${TEST_UPDATES:-}" ]; then      # only for tests: another place for new versions, and its certificate
	mkdir -p "$w/res/raw"; cp "$TEST_UPDATES_CERT" "$w/res/raw/test_cert.pem"
	sed -i "s|https://github.com[^<]*|$TEST_UPDATES|" "$w/res/values/update.xml"
	sed -i 's|<certificates src="system" />|&<certificates src="@raw/test_cert" />|' "$w/res/xml/network.xml"
fi
"$tools/aapt2" compile --dir "$w/res" -o "$w/res.zip"
"$tools/aapt2" link -o "$w/app.apk" -I "$jar" --manifest "$here/AndroidManifest.xml" --java "$w/gen" \
	--min-sdk-version 29 --target-sdk-version 35 --version-code $((a * 10000 + b * 100 + c)) --version-name "$version" "$w/res.zip"
find "$here/src" "$w/gen" -name '*.java' > "$w/sources"
javac --release 17 -Xlint:all,-options,-deprecation,-serial -cp "$jar" -d "$w/classes" "@$w/sources"
"$tools/d8" --release --lib "$jar" --min-api 29 --output "$w/dex" $(find "$w/classes" -name '*.class')
(cd "$w/dex" && zip -qX "$w/app.apk" classes.dex)
"$tools/zipalign" -f 4 "$w/app.apk" "$w/aligned.apk"
if [ -z "${KEYSTORE:-}" ]; then
	KEYSTORE=$w/test.jks; export KEYSTORE_PASSWORD=throwaway
	keytool -genkeypair -keystore "$KEYSTORE" -storepass throwaway -alias kuraboshi -keyalg RSA -keysize 2048 -validity 9999 -dname "CN=Kuraboshi test" 2>/dev/null
fi
"$tools/apksigner" sign --ks "$KEYSTORE" --ks-pass env:KEYSTORE_PASSWORD --out "$out" "$w/aligned.apk"
rm -f "$out.idsig"
printf '{"version": "%s", "code": %d, "file": "%s", "size": %d, "sha256": "%s"}\n' "$version" $((a * 10000 + b * 100 + c)) "$(basename "$out")" "$(stat -c %s "$out")" "$(sha256sum "$out" | cut -c1-64)" > "$(dirname "$out")/android.json"
"$tools/apksigner" verify --print-certs "$out" | head -2
