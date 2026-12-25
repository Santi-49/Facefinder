#!/bin/sh
# Builds src/facefinder/static/fotos.apk with the Android command line tools: sh build.sh <sdk folder>
set -e
cd "$(dirname "$0")"
tools="$1/build-tools/34.0.0"; platform="$1/platforms/android-34/android.jar"
rm -rf out && mkdir -p out/classes
"$tools/aapt2" compile --dir src/main/res -o out/res.zip
"$tools/aapt2" link -I "$platform" --manifest src/main/AndroidManifest.xml --min-sdk-version 24 \
    --target-sdk-version 34 --version-code 2 --version-name 1.1 \
    --rename-manifest-package es.facefinder.tv -o out/raw.apk out/res.zip
javac -nowarn --release 11 -cp "$platform" -d out/classes src/main/java/es/facefinder/tv/*.java
"$tools/d8" --release --min-api 24 --lib "$platform" --output out $(find out/classes -name '*.class')
(cd out && zip -q raw.apk classes.dex)
"$tools/zipalign" -f 4 out/raw.apk out/aligned.apk
[ -f key.jks ] || keytool -genkeypair -keystore key.jks -storepass facefinder -alias app \
    -keyalg RSA -keysize 2048 -validity 20000 -dname "CN=Fotos de casa"
"$tools/apksigner" sign --ks key.jks --ks-pass pass:facefinder --out ../src/facefinder/static/fotos.apk out/aligned.apk
"$tools/apksigner" verify ../src/facefinder/static/fotos.apk
