#!/usr/bin/env python3
"""Run a real kit's whole build on the stand-in game of fake_game.py.

Usage: end_to_end.py KIT       (KIT: "BO3 Mac Builder.app/Contents/Resources/kit" or build/kit)
Translates all 41,044 functions, compiles, links and signs with the real tools. The result cannot
run the game; it shows that the kit is complete and works with this Mac's developer tools.
"""
import os
import subprocess
import sys
import tempfile

import fake_game

DRIVER = """
import sys
sys.path.insert(0, sys.argv[1] + "/tools")
import build_game
build_game.STOCK_SHA256 = build_game.sha256_file(sys.argv[2])
sys.exit(build_game.main(sys.argv[3:]))
"""


def main():
    kit = os.path.abspath(sys.argv[1])
    with tempfile.TemporaryDirectory(prefix="bo3 end to end ") as tmp:
        game = fake_game.write_fake_game(tmp)
        exe = os.path.join(game, "CoDBlkOps3.app", "Contents", "MacOS", "CoDBlkOps3_Exe")
        app = os.path.join(tmp, "Applications", "BO3 Mac.app")
        subprocess.check_call(
            [sys.executable, "-B", "-c", DRIVER, kit, exe, "--game-dir", game, "--work-dir", os.path.join(tmp, "work"),
             "--app-dest", app, "--discard-work"],
            env={**os.environ, "HOME": tmp})
        dylib = os.path.join(app, "Contents", "Resources", "engine", "libbo3_recomp.dylib")
        symbols = subprocess.check_output(["nm", "-gU", dylib], text=True)
        for name in ("_bo3_recomp_entry", "_bo3_register_all_functions", "_orig_g_100e09aa9", "_g_100e07879"):
            if f" {name}\n" not in symbols:
                sys.exit(f"end_to_end: {name} is missing from {dylib}")
        if sys.platform == "darwin":
            subprocess.check_call(["codesign", "--verify", "--deep", "--strict", app])
        print(f"end_to_end: OK ({os.path.getsize(dylib) / 1e6:.0f} MB engine, {symbols.count(' T ')} functions)")


if __name__ == "__main__":
    main()
