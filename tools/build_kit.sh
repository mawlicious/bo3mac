#!/usr/bin/env bash
set -euo pipefail

# Assemble the kit: everything tools/build_game.py needs that is not the player's own game.
#
# Usage: build_kit.sh OUT_DIR OBJ_DIR CPU [CPU...]
#   OBJ_DIR (for make) is relative to the repository: make cannot handle spaces in the path to it.
#   The first CPU is the one the launcher and loader are built for; the runtime is built for each.
#   ./install.sh passes this Mac's CPU, tools/make_builder.sh every CPU clang knows.

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
[ "$#" -ge 3 ] || { echo "Usage: build_kit.sh OUT_DIR OBJ_DIR CPU [CPU...]" >&2; exit 2; }
KIT="$1"; OBJ_REL="$2"; OBJ="$ROOT/$2"; shift 2
export BO3MAC_MCPU="$1"

ZYDIS_DIR="$(python3 "$ROOT/tools/bo3_paths.py" --zydis-dir)"
[ -f "$ZYDIS_DIR/Zydis.o" ] || { echo "Error: run tools/fetch_zydis.sh first" >&2; exit 1; }

mkdir -p "$OBJ"
[ "$OBJ/bo3_lift" -nt "$ZYDIS_DIR/Zydis.o" ] || rm -f "$OBJ/bo3_lift"
make -C "$ROOT" -j"$(python3 "$ROOT/tools/bo3_paths.py" --workers)" \
    BUILD_DIR="$OBJ_REL" ZYDIS_DIR="$ZYDIS_DIR" MCPU="$BO3MAC_MCPU" all

rm -rf "$KIT"
mkdir -p "$KIT/bin" "$KIT/tools" "$KIT/runtime" "$KIT/manifests" "$KIT/app" "$KIT/licenses"
cp "$OBJ/bo3_lift" "$KIT/bin/"
for f in build_game.py bo3_paths.py engine_patches.py gen_m2_glue.py; do cp "$ROOT/tools/$f" "$KIT/tools/"; done
cp "$ROOT/runtime/cpu_state.h" "$ROOT/runtime/shim_helpers.h" "$KIT/runtime/"
cp "$ROOT/manifests/bo3_manifest.json" "$KIT/manifests/"
cp "$ROOT/LICENSE" "$KIT/licenses/bo3mac.txt"
# The lifter contains Zydis, whose MIT notice opens its header.
awk '/^\/\*{20}/ {on=1} on {print} /\*{20}\/$/ {exit}' "$ZYDIS_DIR/amalgamated-dist/Zydis.h" > "$KIT/licenses/Zydis.txt"
grep -q "Permission is hereby granted" "$KIT/licenses/Zydis.txt" || { echo "Error: Zydis license text not found" >&2; exit 1; }

for cpu in "$@"; do
    python3 "$ROOT/tools/build_runtime.py" --mcpu "$cpu" --out "$KIT/runtime_objs/$cpu"
done
bash "$ROOT/tools/build_app.sh" "$KIT/app/BO3 Mac.app" "$OBJ/bo3_loader"
echo "[build_kit] Kit ready: $KIT"
