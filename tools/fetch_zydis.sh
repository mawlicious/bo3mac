#!/usr/bin/env bash
set -euo pipefail

# Download, verify and compile the MIT-licensed Zydis x86_64 decoder the lifter links against.
# Only needed where the lifter is built: BO3 Mac Builder.app ships it ready to run.
#
# Usage: fetch_zydis.sh [--rebuild]     Prints the Zydis folder on its last line.

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="v4.1.0"
URL="https://github.com/zyantific/zydis/releases/download/${VERSION}/zydis-amalgamated.tar.gz"
SHA256="aa9b82be3a37a2998bd8e16cf583bbf2b6c3d80e97dc20504169dc32ca1ced59"

DIR="$(python3 "$ROOT/tools/bo3_paths.py" --zydis-dir)"
STAMP="$DIR/.zydis_stamp"
mkdir -p "$DIR"
STAGE="$(mktemp -d "$DIR/.zydis_stage.XXXXXX")"
trap 'rm -rf "$STAGE"' EXIT

if [ ! -f "$DIR/amalgamated-dist/Zydis.h" ] || [ ! -f "$DIR/amalgamated-dist/Zydis.c" ] ||
   [ "$(cat "$STAMP" 2>/dev/null || true)" != "${VERSION}:${SHA256}" ]; then
    echo "[zydis] Downloading Zydis ${VERSION}..." >&2
    curl -fSL "$URL" -o "$STAGE/zydis.tar.gz"
    GOT="$(shasum -a 256 "$STAGE/zydis.tar.gz" | awk '{print $1}')"
    [ "$GOT" = "$SHA256" ] || { echo "Error: Zydis archive SHA-256 mismatch (got $GOT, expected $SHA256)" >&2; exit 1; }
    tar -xzf "$STAGE/zydis.tar.gz" -C "$STAGE"
    [ -f "$STAGE/amalgamated-dist/Zydis.h" ] || { echo "Error: unexpected Zydis archive layout" >&2; exit 1; }
    rm -rf "$DIR/amalgamated-dist" "$DIR/Zydis.o" "$STAMP"
    mv "$STAGE/amalgamated-dist" "$DIR/amalgamated-dist"
fi

if [ ! -f "$DIR/Zydis.o" ] || [ "${1:-}" = "--rebuild" ]; then
    echo "[zydis] Compiling Zydis.o..." >&2
    clang -arch arm64 -mmacosx-version-min=13.0 -O3 -DNDEBUG -I"$DIR/amalgamated-dist" \
        -c "$DIR/amalgamated-dist/Zydis.c" -o "$STAGE/Zydis.o"
    mv -f "$STAGE/Zydis.o" "$DIR/Zydis.o"
fi
printf '%s\n' "${VERSION}:${SHA256}" > "$STAMP"
echo "$DIR"
