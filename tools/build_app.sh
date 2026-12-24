#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
MCPU="$(python3 "$ROOT/tools/bo3_paths.py" --mcpu)"
APP_OUT="${1:-$ROOT/build/BO3 Mac.app}"
LOADER_BIN="${2:-$ROOT/build/bo3_loader}"
VERSION="${BO3MAC_VERSION:-1.0.0}"

[ -x "$LOADER_BIN" ] || { echo "Error: bo3_loader not built (expected $LOADER_BIN)" >&2; exit 1; }

case "$APP_OUT" in
    *.app) ;;
    *) echo "Error: output path must end in .app (got: $APP_OUT)" >&2; exit 1 ;;
esac

echo "[build_app] Creating app bundle at: $APP_OUT"
rm -rf "$APP_OUT"
mkdir -p "$APP_OUT/Contents/MacOS" "$APP_OUT/Contents/Resources"

echo "[build_app] Compiling BO3MacLauncher (arm64, $MCPU, -O3 -DNDEBUG)..."
clang++ -arch arm64 -mcpu="$MCPU" -mmacosx-version-min=13.0 -std=c++20 -O3 -DNDEBUG -Wall -Wextra -fobjc-arc \
    "$ROOT/launcher/BO3MacLauncher.mm" \
    -framework Cocoa -framework Metal -framework MetalFX \
    -o "$APP_OUT/Contents/MacOS/BO3MacLauncher"

cp "$LOADER_BIN" "$APP_OUT/Contents/MacOS/bo3_loader"
chmod +x "$APP_OUT/Contents/MacOS/bo3_loader" "$APP_OUT/Contents/MacOS/BO3MacLauncher"

python3 "$ROOT/tools/make_icon.py" "$APP_OUT/Contents/Resources/AppIcon.icns"

cat > "$APP_OUT/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleDevelopmentRegion</key>
    <string>en</string>
    <key>CFBundleDisplayName</key>
    <string>BO3 Mac</string>
    <key>CFBundleExecutable</key>
    <string>BO3MacLauncher</string>
    <key>CFBundleIconFile</key>
    <string>AppIcon</string>
    <key>CFBundleIdentifier</key>
    <string>io.github.mawlicious.bo3mac</string>
    <key>CFBundleInfoDictionaryVersion</key>
    <string>6.0</string>
    <key>CFBundleName</key>
    <string>BO3 Mac</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>$VERSION</string>
    <key>CFBundleVersion</key>
    <string>1</string>
    <key>LSArchitecturePriority</key>
    <array>
        <string>arm64</string>
    </array>
    <key>LSMinimumSystemVersion</key>
    <string>13.0</string>
    <key>NSHighResolutionCapable</key>
    <true/>
</dict>
</plist>
PLIST

xattr -cr "$APP_OUT"
codesign --force --deep --sign - "$APP_OUT"
codesign --verify --strict --deep "$APP_OUT"
echo "[build_app] Built $APP_OUT successfully!"
