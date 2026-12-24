#!/usr/bin/env python3
"""Compile the runtime and Metal renderer (none of the game's code) for one Apple Silicon CPU.

Usage: build_runtime.py --mcpu apple-m1 --out DIR
Leaves one .o per source in DIR, and objects.txt naming them in link order.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import os
import shlex
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bo3_paths import detect_workers

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Link order: static initializers run in this order.
SOURCES = [
    "runtime/setjmp_arm64.S",
    "runtime/shim_libcxx.cpp",
    "runtime/runtime_core.c",
    "runtime/shim_libsystem.c",
    "runtime/shim_aspyr_os.c",
    "runtime/shim_aspyr_win32.c",
    "runtime/shim_curl_zlib_steam.c",
    "runtime/steam_bridge.c",
    "runtime/havok_convert.c",
    "runtime/nav_convert.c",
    "runtime/script_fixes.c",
    "runtime/workshop_mac.c",
    "metal/com_thunks.mm",
    "metal/formats.mm",
    "metal/settings_mac.mm",
    "metal/window_mac.mm",
    "metal/dxgi_metal.mm",
    "metal/shader_cache.mm",
    "metal/d3d11_device.mm",
    "metal/d3d11_context.mm",
    "metal/dxbc/dxbc_program.cpp",
    "metal/dxbc/dxbc_to_msl.cpp",
    "runtime/media_avf.mm",
    "runtime/audio_coreaudio.mm",
    "runtime/gamepad_mac.mm",
]


def command(src: str, obj: str, mcpu: str) -> list[str]:
    base = ["-arch", "arm64", "-mmacosx-version-min=13.0"]
    ext = os.path.splitext(src)[1]
    if ext == ".S":
        return ["clang", *base, "-c", os.path.join(ROOT, src), "-o", obj]
    flags = [*base, f"-mcpu={mcpu}", "-O3", "-DNDEBUG", "-Wall", "-Wextra",
             "-I" + os.path.join(ROOT, "runtime"), "-I" + os.path.join(ROOT, "metal")]
    if ext != ".c":
        flags += ["-std=c++20", "-Wno-unused-parameter"]
    if ext == ".mm":
        flags.append("-fobjc-arc")
    return ["clang" if ext == ".c" else "clang++", *flags, "-c", os.path.join(ROOT, src), "-o", obj]


def object_name(src: str) -> str:
    return os.path.splitext(src)[0].replace("/", "_") + ".o"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mcpu", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)

    def compile_one(src: str) -> bool:
        cmd = command(src, os.path.join(args.out, object_name(src)), args.mcpu)
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if r.stdout or r.returncode:
            print(f"{src}:\n{r.stdout}" + (shlex.join(cmd) if r.returncode else ""), file=sys.stderr, flush=True)
        return r.returncode == 0

    print(f"[build_runtime] {len(SOURCES)} files for {args.mcpu}...", flush=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=detect_workers()) as pool:
        if not all(list(pool.map(compile_one, SOURCES))):
            return 1
    with open(os.path.join(args.out, "objects.txt"), "w") as f:
        f.writelines(object_name(s) + "\n" for s in SOURCES)
    return 0


if __name__ == "__main__":
    sys.exit(main())
