#!/bin/sh
# Builds src/facefinder/static/fotos.apk with the Android command line tools:
# python libraries.py <libraries folder>; sh build.sh <sdk folder> <libraries folder>
set -e
tools="$1/build-tools/34.0.0"; platform="$1/platforms/android-34/android.jar"; libraries="$(cd "$2" && pwd)"
cd "$(dirname "$0")"
rm -rf out && mkdir -p out/classes out/java out/res out/jars out/aar
"$tools/aapt2" compile --dir src/main/res -o out/res.zip
mkdir -p out/assets && cp src/main/assets/* ../src/facefinder/static/familjen.woff2 out/assets/

# Each library has its classes, its pictures and what must not be renamed
packages=""
for library in "$libraries"/*.aar; do
    name="$(basename "$library" .aar)"
    unzip -qo "$library" -d "out/aar/$name"
    [ -f "out/aar/$name/classes.jar" ] && cp "out/aar/$name/classes.jar" "out/jars/$name.jar"
    [ -f "out/aar/$name/proguard.txt" ] && cat "out/aar/$name/proguard.txt" >> out/rules.txt && echo >> out/rules.txt
    if [ -n "$(ls -A "out/aar/$name/res" 2>/dev/null)" ]; then
        "$tools/aapt2" compile --dir "out/aar/$name/res" -o "out/res/$name.zip"
        packages="$packages:$(sed -n 's/.*package="\([^"]*\)".*/\1/p' "out/aar/$name/AndroidManifest.xml" | head -1)"
    fi
done
cp "$libraries"/*.jar out/jars/
"$tools/aapt2" link -I "$platform" --manifest src/main/AndroidManifest.xml --min-sdk-version 24 \
    --target-sdk-version 34 --version-code 23 --version-name 1.22 --auto-add-overlay --no-version-vectors \
    --rename-manifest-package es.facefinder.tv --extra-packages "${packages#:}" --java out/java \
    --proguard out/kept.txt -o out/raw.apk $(printf -- '-R %s ' out/res/*.zip) -A out/assets -R out/res.zip
javac -nowarn --release 11 -cp "$platform:$(printf '%s:' out/jars/*.jar)" -d out/classes \
    src/main/java/es/facefinder/tv/*.java $(find out/java -name '*.java')
# Only what is used of the libraries
(cd out/classes && zip -qr ../jars/ours.jar .)
java -cp "$tools/lib/d8.jar" com.android.tools.r8.R8 --release --min-api 24 --lib "$platform" \
    --pg-conf rules.txt --pg-conf out/rules.txt --pg-conf out/kept.txt --output out out/jars/*.jar
(cd out && zip -q raw.apk classes*.dex)
"$tools/zipalign" -f 4 out/raw.apk out/aligned.apk
[ -f key.jks ] || keytool -genkeypair -keystore key.jks -storepass facefinder -alias app \
    -keyalg RSA -keysize 2048 -validity 20000 -dname "CN=Facefinder"
"$tools/apksigner" sign --ks key.jks --ks-pass pass:facefinder --out ../src/facefinder/static/fotos.apk out/aligned.apk
"$tools/apksigner" verify ../src/facefinder/static/fotos.apk
