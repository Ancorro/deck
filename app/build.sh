#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
export ANDROID_HOME="${ANDROID_HOME:-$HOME/Android/sdk}"
export JAVA_HOME="${JAVA_HOME:-$(dirname "$(dirname "$(readlink -f "$(command -v javac)")")")}"

VERSION="${DECK_APP_VERSION:-}"
if [ -n "$VERSION" ]; then echo "[]" > www/hosts.json; else PYTHONPATH=.. python3 -c '
import json
from deck.hosts import host_list
rows = []
for h in host_list.hosts()["hosts"]:
    web = h.get("web") or h.get("url") or ""
    key = h.get("iroh") or ""
    url = web if web.startswith("https://") else (f"iroh:{key}" if key else web)
    if url:
        row = {"name": h["name"], "url": url}
        if key:
            row["key"] = key
        rows.append(row)
print(json.dumps(rows))' > www/hosts.json; fi

[ -d node_modules ] || npm install --no-audit --no-fund -s
[ -d android ] || npx cap add android
npx cap sync android
cp native/*.java android/app/src/main/java/dev/deck/app/
SHERPA_VER="${DECK_SHERPA_VERSION:-2.0.4}"
SHERPA_AAR="sherpa-onnx-${SHERPA_VER}.aar"
mkdir -p .cache android/app/libs
if [ ! -f ".cache/${SHERPA_AAR}" ]; then
  curl -sSL -o ".cache/${SHERPA_AAR}.part" "https://github.com/k2-fsa/sherpa-onnx/releases/download/v${SHERPA_VER}/${SHERPA_AAR}"
  mv ".cache/${SHERPA_AAR}.part" ".cache/${SHERPA_AAR}"
fi
cp ".cache/${SHERPA_AAR}" "android/app/libs/${SHERPA_AAR}"
G=android/app/build.gradle
grep -q "sherpa-onnx" "$G" || sed -i "s|dependencies {|dependencies {\n    implementation files('libs/${SHERPA_AAR}')|" "$G"
export ANDROID_NDK_HOME="${ANDROID_NDK_HOME:-$(ls -d "$ANDROID_HOME"/ndk/* | sort -V | tail -1)}"
ABIS=(); for a in ${DECK_ABIS:-arm64-v8a}; do ABIS+=(-t "$a"); done
rm -rf android/app/src/main/jniLibs
(cd ../tunnel && RUSTFLAGS="${RUSTFLAGS:+$RUSTFLAGS }-C link-arg=-Wl,-z,max-page-size=16384" "${CARGO:-$HOME/.cargo/bin/cargo}" ndk -q "${ABIS[@]}" --platform 24 -o ../app/android/app/src/main/jniLibs build --release --lib)
M=android/app/src/main/AndroidManifest.xml
grep -q 'screenOrientation' "$M" || sed -i 's|android:name=".MainActivity"|android:name=".MainActivity"\n            android:screenOrientation="portrait"|' "$M"
grep -q 'RECORD_AUDIO' "$M" || sed -i 's|<uses-permission android:name="android.permission.INTERNET" />|<uses-permission android:name="android.permission.INTERNET" />\n    <uses-permission android:name="android.permission.RECORD_AUDIO" />\n    <queries><intent><action android:name="android.speech.RecognitionService" /></intent></queries>|' "$M"
grep -q 'android.hardware.microphone' "$M" || sed -i 's|<uses-permission android:name="android.permission.RECORD_AUDIO" />|<uses-permission android:name="android.permission.RECORD_AUDIO" />\n    <uses-feature android:name="android.hardware.microphone" android:required="false" />|' "$M"
grep -q 'android.permission.CAMERA' "$M" || sed -i 's|<uses-permission android:name="android.permission.INTERNET" />|<uses-permission android:name="android.permission.INTERNET" />\n    <uses-permission android:name="android.permission.CAMERA" />|' "$M"
grep -q 'android.hardware.camera' "$M" || sed -i 's|<uses-permission android:name="android.permission.CAMERA" />|<uses-permission android:name="android.permission.CAMERA" />\n    <uses-feature android:name="android.hardware.camera" android:required="false" />|' "$M"
grep -q 'android:host="\*.ts.net"' "$M" || sed -i '0,/<\/intent-filter>/s||</intent-filter>\n            <intent-filter>\n                <action android:name="android.intent.action.VIEW" />\n                <category android:name="android.intent.category.DEFAULT" />\n                <category android:name="android.intent.category.BROWSABLE" />\n                <data android:scheme="https" android:host="*.ts.net" />\n            </intent-filter>|' "$M"
grep -q 'android:scheme="deck"' "$M" || sed -i '0,/<\/intent-filter>/s||</intent-filter>\n            <intent-filter>\n                <action android:name="android.intent.action.VIEW" />\n                <category android:name="android.intent.category.DEFAULT" />\n                <category android:name="android.intent.category.BROWSABLE" />\n                <data android:scheme="deck" />\n            </intent-filter>|' "$M"
grep -q 'FOREGROUND_SERVICE_SPECIAL_USE' "$M" || sed -i 's|<uses-permission android:name="android.permission.INTERNET" />|<uses-permission android:name="android.permission.INTERNET" />\n    <uses-permission android:name="android.permission.FOREGROUND_SERVICE" />\n    <uses-permission android:name="android.permission.FOREGROUND_SERVICE_SPECIAL_USE" />\n    <uses-permission android:name="android.permission.POST_NOTIFICATIONS" />|' "$M"
grep -q 'android:name=".TunnelService"' "$M" || sed -i 's|</application>|    <service android:name=".TunnelService" android:exported="false" android:foregroundServiceType="specialUse">\n            <property android:name="android.app.PROPERTY_SPECIAL_USE_FGS_SUBTYPE" android:value="Local encrypted iroh tunnel proxy for mirrored web sites" />\n        </service>\n    </application>|' "$M"
mkdir -p android/app/src/main/res/xml
cat > android/app/src/main/res/xml/network_security_config.xml <<'XML'
<?xml version="1.0" encoding="utf-8"?>
<network-security-config>
    <domain-config cleartextTrafficPermitted="true">
        <domain includeSubdomains="false">127.0.0.1</domain>
        <domain includeSubdomains="true">localhost</domain>
    </domain-config>
</network-security-config>
XML
grep -q 'networkSecurityConfig' "$M" || sed -i 's|<application|<application android:networkSecurityConfig="@xml/network_security_config"|' "$M"
mkdir -p android/app/src/main/res/drawable android/app/src/main/res/mipmap-anydpi-v26
rm -f android/app/src/main/res/drawable-v24/ic_launcher_foreground.xml
cat > android/app/src/main/res/drawable/ic_launcher_background.xml <<'XML'
<?xml version="1.0" encoding="utf-8"?>
<vector xmlns:android="http://schemas.android.com/apk/res/android"
    android:width="108dp" android:height="108dp" android:viewportWidth="108" android:viewportHeight="108">
    <path android:fillColor="#141414" android:pathData="M0,0h108v108h-108z" />
</vector>
XML
cat > android/app/src/main/res/drawable/ic_launcher_foreground.xml <<'XML'
<?xml version="1.0" encoding="utf-8"?>
<vector xmlns:android="http://schemas.android.com/apk/res/android"
    android:width="108dp" android:height="108dp" android:viewportWidth="108" android:viewportHeight="108">
    <path android:fillColor="#5a5751" android:pathData="M37.2,28.8H70.8A7.2,7.2 0 0 1 78,36V54A7.2,7.2 0 0 1 70.8,61.2H37.2A7.2,7.2 0 0 1 30,54V36A7.2,7.2 0 0 1 37.2,28.8Z" />
    <path android:fillColor="#b3afa6" android:pathData="M37.2,39.6H70.8A7.2,7.2 0 0 1 78,46.8V64.8A7.2,7.2 0 0 1 70.8,72H37.2A7.2,7.2 0 0 1 30,64.8V46.8A7.2,7.2 0 0 1 37.2,39.6Z" />
    <path android:fillColor="#ff4f12" android:pathData="M37.2,50.4H70.8A7.2,7.2 0 0 1 78,57.6V72A7.2,7.2 0 0 1 70.8,79.2H37.2A7.2,7.2 0 0 1 30,72V57.6A7.2,7.2 0 0 1 37.2,50.4Z" />
    <path android:fillColor="#141414" android:pathData="M36,60a3.6,3.6 0 1,0 7.2,0a3.6,3.6 0 1,0 -7.2,0z" />
</vector>
XML
cat > android/app/src/main/res/drawable/ic_stat_deck.xml <<'XML'
<?xml version="1.0" encoding="utf-8"?>
<vector xmlns:android="http://schemas.android.com/apk/res/android"
    android:width="24dp" android:height="24dp" android:viewportWidth="24" android:viewportHeight="24">
    <path android:fillColor="#FFFFFFFF" android:pathData="M5,4h14a2,2 0 0 1 2,2v3H3V6a2,2 0 0 1 2,-2zM3,11h18v3H3v-3zM3,16h18v2a2,2 0 0 1 -2,2H5a2,2 0 0 1 -2,-2v-2z" />
</vector>
XML
for icon in ic_launcher ic_launcher_round; do
  cat > "android/app/src/main/res/mipmap-anydpi-v26/$icon.xml" <<'XML'
<?xml version="1.0" encoding="utf-8"?>
<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">
    <background android:drawable="@drawable/ic_launcher_background" />
    <foreground android:drawable="@drawable/ic_launcher_foreground" />
</adaptive-icon>
XML
done
if [ -z "$VERSION" ]; then
  (cd android && ./gradlew -q assembleDebug)
  cp android/app/build/outputs/apk/debug/app-debug.apk ../deck/static/deck.apk
  echo "APK: $(du -h ../deck/static/deck.apk | cut -f1) at /static/deck.apk"
  exit
fi
IFS=. read -r MA MI PA <<< "${VERSION#v}"
CODE=$((MA * 10000 + MI * 100 + ${PA:-0})); [ "$CODE" -ge 1 ] || CODE=1
sed -i -E "s/versionCode [0-9]+/versionCode $CODE/; s/versionName \"[^\"]*\"/versionName \"${VERSION#v}\"/" android/app/build.gradle
OUT="../dist/deck-${VERSION#v}.apk"; AAB_OUT="../dist/deck-${VERSION#v}.aab"; mkdir -p ../dist
if [ -n "${DECK_KEYSTORE:-}" ]; then
  (cd android && ./gradlew -q assembleRelease bundleRelease)
  BT="$(ls -d "$ANDROID_HOME"/build-tools/* | sort -V | tail -1)"
  "$BT/zipalign" -f -p 4 android/app/build/outputs/apk/release/app-release-unsigned.apk "$OUT.aligned"
  "$BT/apksigner" sign --ks "$DECK_KEYSTORE" --ks-pass env:DECK_KEYSTORE_PASS --ks-key-alias "${DECK_KEY_ALIAS:-deck}" \
    --out "$OUT" "$OUT.aligned"
  rm -f "$OUT.aligned" "$OUT.idsig"
  cp android/app/build/outputs/bundle/release/app-release.aab "$AAB_OUT"
  jarsigner -keystore "$DECK_KEYSTORE" -storepass:env DECK_KEYSTORE_PASS "$AAB_OUT" "${DECK_KEY_ALIAS:-deck}"
  echo "AAB: $(du -h "$AAB_OUT" | cut -f1) at dist/${AAB_OUT##*/}"
else
  (cd android && ./gradlew -q assembleDebug)
  cp android/app/build/outputs/apk/debug/app-debug.apk "$OUT"
  echo "No DECK_KEYSTORE: debug-signed"
fi
echo "APK: $(du -h "$OUT" | cut -f1) at dist/${OUT##*/}"
