#!/usr/bin/env python3
"""Tests of the Builder's engine with a fake toolchain: no Mac, game or network needed.

Run: python3 -m unittest discover -s tests/builder
"""
import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import bo3_paths
import build_game
import engine_patches

ALL_PATCHES = engine_patches.WORKSHOP_PATCHES + engine_patches.CROSSPLAY_PATCHES
PARTS = build_game.NUM_SHARDS + 1

# Stands in for clang, clang++, nm, codesign, xattr and the lifter; what it does depends on its name.
FAKE_TOOL = f"""#!{sys.executable}
import hashlib, os, sys, time
name, args = os.path.basename(sys.argv[0]), sys.argv[1:]
out = args[args.index("-o") + 1] if "-o" in args else None
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(name + " " + " ".join(args) + "\\n")
if name == "bo3_lift":
    text = "ir"
    if args[0] == "--shard":
        exe, low, idx, count = args[1], args[2], int(args[4]), int(args[5])
        data = open(exe, "rb").read()
        sites = {[off for off, *_ in ALL_PATCHES]!r}
        # Each patched site belongs to one part, as each function does in the real lifter.
        mine = [data[s:s + 5].hex() for i, s in enumerate(sites) if count > 1 and i % count == idx]
        text = " ".join([low, str(idx), *mine])
    open(out, "w").write(text)
elif name in ("clang", "clang++"):
    if "--version" in args:
        print("Apple clang version 21.0.0 (fake)")
    elif out and out != "/dev/null":
        src = args[args.index("-c") + 1] if "-c" in args else ""
        if os.environ.get("FAKE_FAIL") and os.environ["FAKE_FAIL"] in src:
            sys.exit("error: made to fail")
        if "shard_" in src:
            time.sleep(float(os.environ.get("FAKE_SLEEP", "0")))
        open(out, "w").write("object of " + (open(src).read() if src else "link"))
elif name == "nm":
    print("0000000100500000 T _g_100500000")
"""


def fake_stock_exe():
    data = bytearray(max(off for off, *_ in ALL_PATCHES) + 16)
    for off, old, _, _ in ALL_PATCHES:
        data[off : off + len(old) // 2] = bytes.fromhex(old)
    return bytes(data)


class BuildGameTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="bo3 builder ")  # with a space, as in real paths
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.kit, self.bin = self.path("kit"), self.path("usr bin")
        os.makedirs(self.bin)
        for name in ("clang", "clang++", "nm", "codesign", "xattr"):
            self.write_tool(os.path.join(self.bin, name))
        self.write_tool(os.path.join(self.kit, "bin", "bo3_lift"))
        for d, names in {
            "tools": ("build_game.py", "bo3_paths.py", "engine_patches.py", "gen_m2_glue.py"),
            "runtime": ("cpu_state.h", "shim_helpers.h"), "manifests": ("bo3_manifest.json",),
        }.items():
            os.makedirs(os.path.join(self.kit, d))
            for n in names:
                shutil.copy(os.path.join(ROOT, d, n), os.path.join(self.kit, d, n))
        self.write(os.path.join(self.kit, "runtime_objs", "apple-m1", "objects.txt"), "a.o\nb.o\n")
        launcher = os.path.join(self.kit, "app", "BO3 Mac.app", "Contents", "MacOS", "BO3MacLauncher")
        self.write(launcher, "launcher")
        os.chmod(launcher, 0o755)

        self.game = self.path("Steam Library", "Call of Duty Black Ops III")
        self.exe = os.path.join(self.game, "CoDBlkOps3.app", "Contents", "MacOS", "CoDBlkOps3_Exe")
        os.makedirs(os.path.dirname(self.exe))
        with open(self.exe, "wb") as f:
            f.write(fake_stock_exe())
        self.stock = build_game.sha256_file(self.exe)
        self.home, self.work = self.path("home"), self.path("home", "work")
        self.app = self.path("Applications", "BO3 Mac.app")
        os.makedirs(self.home)
        self.log = self.path("tools.log")
        self.write(self.log, "")

    def path(self, *parts):
        return os.path.join(self.tmp, *parts)

    def write(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def write_tool(self, path):
        self.write(path, FAKE_TOOL)
        os.chmod(path, 0o755)

    def read(self, path):
        with open(path) as f:
            return f.read()

    def start(self, *args, **env):
        # The stock checksum is the only thing replaced: the rest is the shipped script.
        driver = ("import sys; sys.path.insert(0, sys.argv.pop(1)); import build_game; "
                  "build_game.STOCK_SHA256 = sys.argv.pop(1); sys.exit(build_game.main(sys.argv[1:]))")
        return subprocess.Popen(
            [sys.executable, "-B", "-c", driver, os.path.join(self.kit, "tools"), self.stock, "--events",
             "--game-dir", self.game, "--work-dir", self.work, "--app-dest", self.app, *args],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            env={"PATH": self.bin + ":/usr/bin:/bin", "HOME": self.home, "FAKE_LOG": self.log,
                 "BO3MAC_MCPU": "apple-m3", **env},
        )

    def build(self, *args, **env):
        self.write(self.log, "")
        proc = self.start(*args, **env)
        with proc.stdin:  # open until the build ends: closing it means "stop"
            lines = proc.stdout.read().splitlines()
        proc.stdout.close()
        proc.wait()
        self.assertEqual([l for l in lines if not l.startswith("@@")], [], "unexpected plain output")
        return proc.returncode, [json.loads(l[2:]) for l in lines]

    def compiled_parts(self):
        return sum(l.startswith("clang ") and "shard_" in l for l in self.read(self.log).splitlines())

    def engine(self, name):
        return os.path.join(self.app, "Contents", "Resources", "engine", name)

    def test_builds_a_self_contained_app_and_cleans_up(self):
        before = build_game.sha256_file(self.exe), os.stat(self.exe).st_mtime_ns
        code, events = self.build("--discard-work")
        self.assertEqual(code, 0, events)
        self.assertEqual(events[-1]["event"], "done")
        self.assertEqual(events[-1]["app"], self.app)
        self.assertTrue(os.path.isfile(self.engine("libbo3_recomp.dylib")))
        self.assertIn("crossplay=1", self.read(self.engine(".build_stamp")))
        self.assertTrue(os.access(os.path.join(self.app, "Contents", "MacOS", "BO3MacLauncher"), os.X_OK))
        self.assertEqual(self.compiled_parts(), PARTS)
        self.assertFalse(os.path.exists(self.work))
        self.assertEqual(os.listdir(os.path.dirname(self.app)), ["BO3 Mac.app"])
        self.assertEqual((build_game.sha256_file(self.exe), os.stat(self.exe).st_mtime_ns), before)
        settings = self.read(os.path.join(self.home, "Library/Application Support/bo3mac/settings.ini"))
        self.assertEqual(settings, f"game_dir={self.game}\n")

    def test_progress_only_moves_forward(self):
        _, events = self.build()
        fractions = [e["fraction"] for e in events if "fraction" in e]
        self.assertEqual(fractions, sorted(fractions))
        self.assertLessEqual(fractions[-1], 1)
        progress = [e for e in events if e["event"] == "progress"]
        self.assertEqual(len(progress), PARTS)
        self.assertEqual(progress[-1]["seconds_left"], 0)

    def test_every_part_is_lifted_from_the_patched_copy(self):
        self.build()
        lifts = [l for l in self.read(self.log).splitlines() if l.startswith("bo3_lift --shard")]
        self.assertEqual(len(lifts), PARTS)
        for line in lifts:
            self.assertIn("CoDBlkOps3_Exe.lift", line)

    def test_stopping_ends_the_tools_and_the_next_build_continues(self):
        for stop in ("close stdin", "terminate"):
            with self.subTest(stop):
                shutil.rmtree(self.work, ignore_errors=True)
                self.write(self.log, "")
                proc = self.start(FAKE_SLEEP="0.3")
                for line in proc.stdout:
                    if '"progress"' in line:
                        break
                if stop == "terminate":
                    proc.send_signal(signal.SIGTERM)
                else:
                    proc.stdin.close()
                t0 = time.monotonic()
                rest = proc.stdout.read()
                self.assertEqual(proc.wait(), 130, rest)
                self.assertLess(time.monotonic() - t0, 5)
                self.assertIn('"cancelled"', rest)
                proc.stdin.close()
                proc.stdout.close()
                self.assertFalse(os.path.exists(self.app))
                code, events = self.build()
                self.assertEqual(code, 0, events)
                self.assertGreater(self.compiled_parts(), 0)
                self.assertLess(self.compiled_parts(), PARTS)
                shutil.rmtree(self.app)

    def test_changing_crossplay_recompiles_only_what_it_affects(self):
        self.build()
        code, _ = self.build()
        self.assertEqual((code, self.compiled_parts()), (0, 0))
        self.build("--no-crossplay")
        self.assertEqual(self.compiled_parts(), len(engine_patches.CROSSPLAY_PATCHES))
        self.assertIn("crossplay=0", self.read(self.engine(".build_stamp")))

    def test_rebuild_recompiles_everything(self):
        self.build()
        self.build("--rebuild")
        self.assertEqual(self.compiled_parts(), PARTS)

    def test_a_failure_is_reported_and_leaves_the_old_app(self):
        self.write(os.path.join(self.app, "old"), "still here")
        for part in ("shard_042", "gen_registry"):
            with self.subTest(part):
                code, events = self.build(FAKE_FAIL=part)
                self.assertEqual(code, 1)
                self.assertEqual(events[-1]["event"], "error")
                self.assertIn(f"Compiling {part}", events[-1]["text"])
                self.assertIn("made to fail", events[-1]["text"])
                self.assertEqual(self.read(os.path.join(self.app, "old")), "still here")

    def test_old_developer_tools_are_noticed_before_the_build(self):
        code, events = self.build(FAKE_FAIL="probe")
        self.assertEqual(code, 1)
        self.assertIn("developer tools are too old", events[-1]["text"])
        self.assertEqual(self.compiled_parts(), 0)

    def test_replaces_the_old_app(self):
        self.write(os.path.join(self.app, "old"), "")
        code, _ = self.build()
        self.assertEqual(code, 0)
        self.assertFalse(os.path.exists(os.path.join(self.app, "old")))
        self.assertEqual(os.listdir(os.path.dirname(self.app)), ["BO3 Mac.app"])

    def test_a_modified_game_is_refused(self):
        with open(self.exe, "ab") as f:
            f.write(b"!")
        code, events = self.build()
        self.assertEqual(code, 1)
        self.assertIn("Verify integrity", events[-1]["text"])
        code, _ = self.build("--allow-unverified")
        self.assertEqual(code, 0)
        self.assertIn("crossplay=0", self.read(self.engine(".build_stamp")))

    def test_a_missing_game_is_reported(self):
        os.remove(self.exe)
        code, events = self.build()
        self.assertEqual(code, 1)
        self.assertIn("was not found", events[-1]["text"])

    def test_settings_keep_other_keys(self):
        path = os.path.join(self.home, "Library/Application Support/bo3mac/settings.ini")
        self.write(path, "# comment\nmetalfx=0\ngame_dir=/old\n")
        self.build()
        self.assertEqual(self.read(path), f"# comment\nmetalfx=0\ngame_dir={self.game}\ncache_dir={self.work}\n")

    def test_settings_replace_every_copy_of_a_key(self):
        path = os.path.join(self.home, "Library/Application Support/bo3mac/settings.ini")
        self.write(path, "game_dir=/first\nmetalfx=0\ngame_dir=/last\n")  # readers use the last one
        self.build("--discard-work")
        self.assertEqual(self.read(path), f"game_dir={self.game}\nmetalfx=0\ngame_dir={self.game}\n")

    def test_waits_for_another_install_to_finish(self):
        other = os.path.join(os.path.dirname(self.app), ".BO3 Mac.app.new", "from another build")
        self.write(other, "")
        lock_path = os.path.join(self.home, "Library/Application Support/bo3mac/.install.lock")
        self.write(lock_path, "")
        with open(lock_path) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            proc = self.start()
            with proc.stdin, proc.stdout:
                for line in proc.stdout:
                    if "Installing" in line:
                        break
                time.sleep(0.5)
                self.assertTrue(os.path.exists(other))
                self.assertFalse(os.path.exists(self.app))
                fcntl.flock(lock, fcntl.LOCK_UN)
                rest = proc.stdout.read()
            self.assertEqual(proc.wait(), 0, rest)
        self.assertEqual(os.listdir(os.path.dirname(self.app)), ["BO3 Mac.app"])

    def test_stopping_ends_the_wait_for_another_install(self):
        self.write(os.path.join(self.app, "old"), "")
        lock_path = os.path.join(self.home, "Library/Application Support/bo3mac/.install.lock")
        self.write(lock_path, "")
        with open(lock_path) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            proc = self.start()
            self.addCleanup(proc.kill)
            with proc.stdin, proc.stdout:
                for line in proc.stdout:
                    if "Installing" in line:
                        break
                time.sleep(0.3)
                proc.stdin.close()
                self.assertEqual(proc.wait(timeout=5), 130)  # with the lock still held
                self.assertIn('"cancelled"', proc.stdout.read())
        self.assertEqual(os.listdir(self.app), ["old"])

    def test_a_stopped_build_does_not_install_when_the_lock_is_free(self):
        procs = build_game.Processes()
        procs.stop()
        with mock.patch.dict(os.environ, HOME=self.home), self.assertRaises(build_game.Cancelled):
            with build_game.user_lock(".install.lock", procs.check):
                self.fail("went on to install")

    def test_stopping_during_the_final_copy_keeps_the_old_app(self):
        parent, new = os.path.dirname(self.app), self.path("stage", "BO3 Mac.app")
        self.write(os.path.join(self.app, "old"), "")
        self.write(os.path.join(new, "new"), "")
        procs = build_game.Processes()
        args = build_game.parse_args(["--game-dir", self.game, "--work-dir", self.work])
        build = build_game.Build(args, build_game.Reporter(True), procs)

        def copy_to_another_disk(src, dst):
            shutil.copytree(src, dst)
            procs.stop()

        with mock.patch.object(shutil, "move", copy_to_another_disk), self.assertRaises(build_game.Cancelled):
            build.replace_app(new, parent, self.app)
        self.assertEqual(os.listdir(parent), ["BO3 Mac.app"])
        self.assertEqual(os.listdir(self.app), ["old"])

    def test_the_app_and_its_game_folder_are_saved_as_one_install(self):
        folder = os.path.join(self.home, "Library/Application Support/bo3mac")
        self.write(os.path.join(folder, ".settings.lock"), "")
        with open(os.path.join(folder, ".settings.lock")) as settings_lock:
            fcntl.flock(settings_lock, fcntl.LOCK_EX)
            proc = self.start("--discard-work")
            self.addCleanup(proc.kill)
            with proc.stdin, proc.stdout:
                deadline = time.monotonic() + 30
                while not os.path.exists(self.app) and time.monotonic() < deadline:
                    time.sleep(0.05)
                time.sleep(0.3)
                with open(os.path.join(folder, ".install.lock")) as install_lock:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(install_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.assertTrue(os.listdir(os.path.join(self.work, "core_shards")))  # kept until all is saved
                fcntl.flock(settings_lock, fcntl.LOCK_UN)
                rest = proc.stdout.read()
            self.assertEqual(proc.wait(), 0, rest)
        self.assertIn(f"game_dir={self.game}\n", self.read(os.path.join(folder, "settings.ini")))

    def test_a_line_break_in_a_path_cannot_add_settings(self):
        odd = self.path("Steam\nfriends_only=0")
        os.rename(self.game, odd)
        self.game = odd
        code, events = self.build()
        self.assertEqual(code, 1, events)
        self.assertIn("line break", events[-1]["text"])
        self.assertFalse(os.path.exists(os.path.join(self.home, "Library/Application Support/bo3mac/settings.ini")))

    def test_discarding_leaves_other_files_in_the_work_folder(self):
        self.write(os.path.join(self.work, "mine.txt"), "")
        self.build("--discard-work")
        self.assertEqual(os.listdir(self.work), ["mine.txt"])


class PatchTest(unittest.TestCase):
    def test_patches_apply_at_their_offsets(self):
        data = bytearray(fake_stock_exe())
        self.assertEqual(engine_patches.apply_patches(data, crossplay=True), len(ALL_PATCHES))
        for off, _, new, desc in ALL_PATCHES:
            self.assertEqual(data[off : off + len(new) // 2].hex(), new, desc)

    def test_without_crossplay_only_workshop_sites_change(self):
        data = bytearray(fake_stock_exe())
        engine_patches.apply_patches(data, crossplay=False)
        for off, old, _, desc in engine_patches.CROSSPLAY_PATCHES:
            self.assertEqual(data[off : off + len(old) // 2].hex(), old, desc)

    def test_a_mismatch_changes_nothing(self):
        data = bytearray(fake_stock_exe())
        data[ALL_PATCHES[-1][0]] ^= 0xFF
        before = bytes(data)
        with self.assertRaises(engine_patches.PatchMismatch):
            engine_patches.apply_patches(data, crossplay=True)
        self.assertEqual(data, before)


class RuntimeChoiceTest(unittest.TestCase):
    def test_picks_the_newest_runtime_the_chip_can_run(self):
        with tempfile.TemporaryDirectory() as kit:
            for cpu in ("apple-m1", "apple-m2", "apple-m4", "apple-m10"):
                os.makedirs(os.path.join(kit, "runtime_objs", cpu))
            old, build_game.KIT = build_game.KIT, kit
            self.addCleanup(setattr, build_game, "KIT", old)
            for mcpu, want in {"apple-m1": "apple-m1", "apple-m3": "apple-m2", "apple-m9": "apple-m4",
                               "apple-m10": "apple-m10", "something-else": "apple-m1"}.items():
                self.assertEqual(os.path.basename(build_game.pick_runtime(mcpu)), want, mcpu)


@unittest.skipUnless(sys.platform == "darwin", "only macOS quarantines downloads")
class QuarantineTest(unittest.TestCase):
    def test_copies_of_a_downloaded_kit_are_not_quarantined(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = os.path.join(tmp, "src"), os.path.join(tmp, "dst")
            with open(src, "w") as f:
                f.write("tool")
            os.chmod(src, 0o755)
            subprocess.check_call(["/usr/bin/xattr", "-w", "com.apple.quarantine", "0081;00000000;Safari;", src])
            build_game.copy_plain(src, dst)
            flags = subprocess.check_output(["/usr/bin/xattr", dst], text=True)
            self.assertNotIn("com.apple.quarantine", flags)
            self.assertTrue(os.access(dst, os.X_OK))


@unittest.skipUnless(shutil.which("c++"), "needs a C++ compiler")
class GameLocatorTest(unittest.TestCase):
    """launcher/game_locator.h, which the Builder and the launcher share."""

    SOURCE = """
#include "game_locator.h"
#include <cstdio>
int main(int argc, char **argv) {
    if (argc == 2 && std::string(argv[1]) == "--auto") printf("%s\\n", bo3::autodetect_game_dir("").c_str());
    for (int i = 1; i < argc; i++) printf("%s|%d\\n", bo3::resolve_game_dir(argv[i]).c_str(), bo3::is_windows_copy(argv[i]));
}
"""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        src, self.bin = os.path.join(self.tmp, "t.cpp"), os.path.join(self.tmp, "t")
        with open(src, "w") as f:
            f.write(self.SOURCE)
        subprocess.check_call(["c++", "-std=c++20", "-Wall", "-Wextra", "-Werror", "-I" + os.path.join(ROOT, "launcher"),
                               src, "-o", self.bin])
        self.library = os.path.join(self.tmp, "My Drive", "SteamLibrary")
        self.game = os.path.join(self.library, "steamapps", "common", "Call of Duty Black Ops III")
        self.exe = os.path.join(self.game, "CoDBlkOps3.app", "Contents", "MacOS", "CoDBlkOps3_Exe")
        os.makedirs(os.path.dirname(self.exe))
        open(self.exe, "w").close()

    def run_it(self, *args, **env):
        return subprocess.check_output([self.bin, *args], text=True, env={**os.environ, **env}).splitlines()

    def test_accepts_anything_that_leads_to_the_game(self):
        for path in (self.game, self.game + "/", self.game + "/CoDBlkOps3.app", self.exe, self.library,
                     self.library + "/steamapps", self.library + "/steamapps/common", os.path.dirname(self.library)):
            self.assertEqual(self.run_it(path), [self.game + "|0"], path)

    def test_rejects_other_folders_and_knows_the_windows_version(self):
        windows = os.path.join(self.tmp, "Windows")
        os.makedirs(windows)
        open(os.path.join(windows, "BlackOps3.exe"), "w").close()
        self.assertEqual(self.run_it(self.tmp, windows, windows + "/BlackOps3.exe", "/", "/nowhere"),
                         ["|0", "|1", "|1", "|0", "|0"])

    def test_finds_the_game_through_steams_library_list(self):
        steam = os.path.join(self.tmp, "Library", "Application Support", "Steam", "steamapps")
        os.makedirs(steam)
        with open(os.path.join(steam, "libraryfolders.vdf"), "w") as f:
            f.write('"libraryfolders"\n{\n\t"0"\n\t{\n\t\t"path"\t\t"/gone"\n\t}\n'
                    f'\t"1"\n\t{{\n\t\t"path"\t\t"{self.library}"\n\t}}\n}}\n')
        self.assertEqual(self.run_it("--auto", HOME=self.tmp, BO3_GAME_DIR="")[0], self.game)


class ConstantsTest(unittest.TestCase):
    def test_manifest_describes_the_stock_executable(self):
        with open(os.path.join(ROOT, "manifests", "bo3_manifest.json")) as f:
            self.assertEqual(json.load(f)["binary_sha256"], bo3_paths.STOCK_SHA256)


if __name__ == "__main__":
    unittest.main()
