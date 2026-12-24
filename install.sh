#!/usr/bin/env bash
set -euo pipefail

# =============================================================================
# bo3mac — One-Command Native Apple Silicon Installer for Black Ops III
# Works on ANY Apple Silicon Mac (M1 / M2 / M3 / M4 / M5 / M6+ Base/Pro/Max/Ultra).
# Uses your own Steam installation of Call of Duty: Black Ops III (zero game
# assets are downloaded or modified inside Steam).
#
# Prefer no Terminal? BO3 Mac Builder.app does the same from a window. Both assemble
# a kit (tools/build_kit.sh) and hand it to tools/build_game.py; this script makes the
# kit from source on your Mac, the Builder carries it ready-made.
# =============================================================================

ROOT="$(cd "$(dirname "$0")" && pwd)"
APP_DEST="/Applications/BO3 Mac.app"
ALLOW_UNVERIFIED=0
ZYDIS_ARGS=()
GAME_ARGS=()

usage() {
    cat <<'EOF'
Usage: ./install.sh [options]

  --game-dir PATH      Path to Steam "Call of Duty Black Ops III" folder (auto-detected if omitted)
  --cache-dir PATH     Directory for compiled ARM64 build cache (default: ~/Library/Caches/bo3mac)
  --no-crossplay       Skip the optional Windows v100 online cross-play shard patch
  --rebuild            Force full recompilation of all ARM64 shards from scratch
  --skip-app-install   Build ./build/BO3 Mac.app without copying to /Applications
  --allow-unverified   Proceed even if CoDBlkOps3_Exe SHA-256 differs from stock Steam macOS v98
  --help               Show this help
EOF
}

step() { printf '\n\033[1;33m[%s]\033[0m %s\n' "$1" "$2"; }
ok()   { printf '\033[0;32m  ✓ %s\033[0m\n' "$1"; }
warn() { printf '\033[0;33m  ! %s\033[0m\n' "$1"; }
die()  { printf '\033[0;31mError: %s\033[0m\n' "$1" >&2; exit 1; }

while [ "$#" -gt 0 ]; do
    case "$1" in
        --game-dir)
            [ "$#" -ge 2 ] || die "--game-dir requires a folder path"
            shift
            export BO3_GAME_DIR="$1"
            ;;
        --cache-dir)
            [ "$#" -ge 2 ] || die "--cache-dir requires a folder path"
            shift
            export BO3MAC_CACHE_DIR="$1"
            ;;
        --no-crossplay)     GAME_ARGS+=("$1") ;;
        --allow-unverified) GAME_ARGS+=("$1"); ALLOW_UNVERIFIED=1 ;;
        --rebuild)          GAME_ARGS+=("$1"); ZYDIS_ARGS+=("$1") ;;
        --skip-app-install) APP_DEST="$ROOT/build/BO3 Mac.app" ;;
        --help)             usage; exit 0 ;;
        *)                  die "Unknown option: $1 (see --help)" ;;
    esac
    shift
done

echo "======================================================================"
echo "  bo3mac — Native Apple Silicon Installer for Black Ops III"
echo "  Zero Rosetta 2 • Direct Metal • MetalFX • Live F10 / ⌘, Settings"
echo "======================================================================"

# 1. Verify Apple Silicon + Xcode Command Line Tools
step "1/4" "Checking Apple Silicon hardware and macOS developer tools..."
ARCH="$(uname -m)"
[ "$ARCH" = "arm64" ] || die "bo3mac requires an Apple Silicon (arm64) Mac (detected: $ARCH)."

if ! command -v clang >/dev/null 2>&1 || ! command -v clang++ >/dev/null 2>&1 || ! command -v make >/dev/null 2>&1; then
    warn "Apple Xcode Command Line Tools are not installed yet."
    echo "    Opening Apple's installer prompt now..."
    xcode-select --install 2>/dev/null || true
    die "Finish installing Command Line Tools, then re-run ./install.sh"
fi
command -v python3 >/dev/null 2>&1 || die "python3 not found (install Xcode Command Line Tools)."
command -v curl >/dev/null 2>&1 || die "curl not found."

CHIP="$(sysctl -n machdep.cpu.brand_string 2>/dev/null || echo 'Apple Silicon')"
MCPU="$(python3 "$ROOT/tools/bo3_paths.py" --mcpu)"
WORKERS="$(python3 "$ROOT/tools/bo3_paths.py" --workers)"
CACHE_DIR="$(python3 "$ROOT/tools/bo3_paths.py" --cache-dir)"
mkdir -p "$CACHE_DIR"
ok "Detected: $CHIP (clang target: -mcpu=$MCPU, $WORKERS parallel workers)"
ok "Build cache: $CACHE_DIR"

# 2. Locate user's Steam installation of Call of Duty: Black Ops III
step "2/4" "Locating your Steam installation of Call of Duty: Black Ops III..."
GAME_DIR="$(python3 "$ROOT/tools/bo3_paths.py" --game-dir 2>/dev/null || true)"
if [ -z "$GAME_DIR" ]; then
    warn "Could not auto-detect Black Ops III in standard Steam libraries."
    if [ -t 0 ]; then
        printf "    Drag & drop your \"Call of Duty Black Ops III\" folder here and press Enter: "
        read -r USER_DIR
        USER_DIR="$(python3 -c 'import shlex, sys
s = sys.argv[1].strip()
try:
    parts = shlex.split(s)
    print(parts[0].rstrip("/") if parts else s.rstrip("/"))
except ValueError:
    print(s.strip("\"\x27").rstrip("/"))' "$USER_DIR")"
        export BO3_GAME_DIR="$USER_DIR"
        GAME_DIR="$(python3 "$ROOT/tools/bo3_paths.py" --game-dir 2>/dev/null || true)"
    fi
fi
[ -n "$GAME_DIR" ] || die "Could not find CoDBlkOps3.app. Install Black Ops III via Steam first, or pass --game-dir <path>."
export BO3_GAME_DIR="$GAME_DIR"
ok "Found Steam BO3: $GAME_DIR"
EXE_SHA="$(shasum -a 256 "$GAME_DIR/CoDBlkOps3.app/Contents/MacOS/CoDBlkOps3_Exe" | awk '{print $1}')"
if [ "$EXE_SHA" != "$(python3 "$ROOT/tools/bo3_paths.py" --stock-sha256)" ] && [ "$ALLOW_UNVERIFIED" -ne 1 ]; then
    die "CoDBlkOps3_Exe is modified or not the current macOS version (SHA-256 $EXE_SHA). Run Steam -> Properties -> Installed Files -> Verify integrity of game files, then retry."
fi

# 3. Make the kit from source: lifter, loader, Metal renderer, audio, input, Steam bridge, launcher
step "3/4" "Compiling bo3mac for $MCPU..."
export BO3MAC_CACHE_DIR="$CACHE_DIR" BO3MAC_MCPU="$MCPU"
bash "$ROOT/tools/fetch_zydis.sh" ${ZYDIS_ARGS[@]+"${ZYDIS_ARGS[@]}"} >/dev/null
bash "$ROOT/tools/build_kit.sh" "$ROOT/build/kit" build "$MCPU"
ok "bo3mac compiled"

# 4. Recompile the player's own engine, link it and install the app
step "4/4" "Recompiling Black Ops III into native $MCPU ARM64 machine code (~2–4 minutes)..."
python3 -B "$ROOT/build/kit/tools/build_game.py" --game-dir "$GAME_DIR" --work-dir "$CACHE_DIR" \
    --app-dest "$APP_DEST" ${GAME_ARGS[@]+"${GAME_ARGS[@]}"}
rm -rf "$CACHE_DIR/rt_objs"  # left by versions before the Builder

echo ""
echo "======================================================================"
echo "  Installation Complete!"
echo "======================================================================"
echo "  • Open Steam (for online co-op/Zombies), then double-click BO3 Mac"
echo "    (its location is on the \"Installed\" line above)."
echo "  • Optimal graphics settings were automatically tuned for your $CHIP."
echo "  • Press F10 (fn+F10 on Mac keyboards) or Cmd+, anytime in-game to"
echo "    tweak MetalFX, Lossy RT, Frame Latency, HUD, or Friends-Only live!"
echo "======================================================================"
