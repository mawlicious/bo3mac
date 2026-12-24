#!/usr/bin/env bash
set -euo pipefail

# Make "BO3 Mac Builder.app": the graphical builder that carries everything except the player's
# own game, so that a Mac with Apple's Command Line Tools needs nothing else and no network.
#
#   bash tools/make_builder.sh        Needs an Apple Silicon Mac with the Command Line Tools.
#
# Output: build/builder/BO3 Mac Builder.app and build/builder/BO3-Mac-Builder.zip
# BO3MAC_VERSION sets the version both apps show (default 1.0.0).

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
export BO3MAC_VERSION="${BO3MAC_VERSION:-1.0.0}"
OUT="$ROOT/build/builder"
APP="$OUT/BO3 Mac Builder.app"
ZIP="$OUT/BO3-Mac-Builder.zip"

[ "$(uname -m)" = "arm64" ] || { echo "Error: needs an Apple Silicon Mac" >&2; exit 1; }

# Runtime for every chip this clang can tune for; build_game.py picks the player's.
CPUS=()
for gen in 1 2 3 4 5 6; do
    if clang -arch arm64 -mcpu="apple-m$gen" -x c -c /dev/null -o /dev/null 2>/dev/null; then CPUS+=("apple-m$gen"); fi
done
[ "${CPUS[0]:-}" = "apple-m1" ] || { echo "Error: clang does not support -mcpu=apple-m1" >&2; exit 1; }
echo "[make_builder] CPUs: ${CPUS[*]}"

bash "$ROOT/tools/fetch_zydis.sh" >/dev/null
rm -rf "$APP" "$ZIP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
bash "$ROOT/tools/build_kit.sh" "$APP/Contents/Resources/kit" build/builder/obj "${CPUS[@]}"

echo "[make_builder] Compiling the Builder..."
clang++ -arch arm64 -mcpu=apple-m1 -mmacosx-version-min=13.0 -std=c++20 -O2 -DNDEBUG -Wall -Wextra -fobjc-arc \
    -I"$ROOT/launcher" -DBO3_STOCK_SHA256="\"$(python3 "$ROOT/tools/bo3_paths.py" --stock-sha256)\"" \
    "$ROOT/builder/BO3MacBuilder.mm" -framework Cocoa -o "$APP/Contents/MacOS/BO3MacBuilder"
python3 "$ROOT/tools/make_icon.py" "$APP/Contents/Resources/AppIcon.icns" --builder
sed "s/@VERSION@/$BO3MAC_VERSION/" "$ROOT/builder/Info.plist" > "$APP/Contents/Info.plist"
plutil -lint "$APP/Contents/Info.plist" >/dev/null

# Nothing may depend on what happens to be installed on the Mac that packaged it.
for f in "$APP/Contents/MacOS/BO3MacBuilder" "$APP/Contents/Resources/kit/bin/bo3_lift" \
         "$APP/Contents/Resources/kit/app/BO3 Mac.app/Contents/MacOS/"*; do
    if otool -L "$f" | tail -n +2 | awk '{print $1}' | grep -vE '^(/usr/lib/|/System/Library/)'; then
        echo "Error: $f links a library that is not part of macOS (above)" >&2; exit 1
    fi
done

xattr -cr "$APP"
codesign --force --sign - "$APP/Contents/Resources/kit/bin/bo3_lift"
codesign --force --sign - "$APP"
codesign --verify --strict "$APP"
# No AppleDouble files: some unzippers leave them in the bundle, which breaks its signature.
(cd "$OUT" && ditto -c -k --norsrc --noextattr --keepParent "$(basename "$APP")" "$(basename "$ZIP")")
echo "[make_builder] $ZIP ($(du -h "$ZIP" | cut -f1 | tr -d ' '))"
