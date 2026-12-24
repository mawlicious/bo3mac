#!/usr/bin/env python3
"""Build BO3 Mac.app from a player's own copy of Black Ops III.

Runs from a kit (tools/build_kit.sh): the prebuilt lifter, runtime objects and launcher, plus
this script. Needs only what Apple's Command Line Tools provide (clang, nm, python3), no network.
Both BO3 Mac Builder.app and ./install.sh run it; with --events it reports progress as one JSON
object per line, prefixed with "@@", for the app to read.

The game's files are only read. Everything is written to --work-dir and the finished app.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import fcntl
import hashlib
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine_patches
from bo3_paths import STOCK_SHA256, detect_apple_mcpu, detect_workers

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_NAME = "BO3 Mac.app"
DYLIB_NAME = "libbo3_recomp.dylib"

NUM_SHARDS = 80
CORE_RANGE = ("0x1004a0000", "0x1016263d8")
EXTRA_RANGE = ("0x10044a000", "0x1004a0000")
MIN_FREE_BYTES = 3 * 1000**3

MINOS = "-mmacosx-version-min=13.0"
GLUE_SOURCES = ("gen_aspyr_weak", "gen_binds", "gen_registry", "gen_extra_reg")
LINK_LIBS = ["-lz", "-lcurl"]
FRAMEWORKS = [
    "Metal", "MetalFX", "QuartzCore", "Cocoa", "CoreGraphics", "ImageIO",
    "AVFoundation", "VideoToolbox", "CoreMedia", "CoreVideo", "CoreFoundation",
    "AudioToolbox", "CoreAudio", "GameController", "CoreHaptics",
]


class BuildError(Exception):
    """A failure to show the player: the first line says what happened and what to do."""


class Cancelled(Exception):
    pass


def tool_error(what: str, output: str) -> BuildError:
    return BuildError(f"{what} failed.\nTry again. If it keeps failing, report it with the details below.\n"
                      f"{output.strip()[-3000:]}")


class Reporter:
    """Progress for a terminal, or as events for the Builder."""

    def __init__(self, events: bool):
        self.events = events
        self._lock = threading.Lock()
        self._printed = 0.0

    def _emit(self, kind: str, text: str, **fields) -> None:
        with self._lock:
            if self.events:
                print("@@" + json.dumps({"event": kind, "text": text, **fields}), flush=True)
            else:
                print(text, flush=True)

    def step(self, text: str, fraction: float) -> None:
        self._emit("step", text, fraction=round(fraction, 4))

    def progress(self, text: str, fraction: float, seconds_left: float | None) -> None:
        if not self.events and fraction - self._printed < 0.1:
            return  # a terminal needs a sign of life, not every part
        self._printed = fraction
        left = None if seconds_left is None else int(seconds_left)
        self._emit("progress", text, fraction=round(fraction, 4), seconds_left=left)

    def log(self, text: str) -> None:
        self._emit("log", text)

    def done(self, app: str) -> None:
        self._emit("done", f"Installed {app}", app=app)

    def cancelled(self) -> None:
        self._emit("cancelled", "Stopped.")

    def failed(self, text: str) -> None:
        if self.events:
            self._emit("error", text)
        else:
            print(f"Error: {text}", file=sys.stderr, flush=True)


class Processes:
    """Runs the build's tools and can stop all of them at once."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running: set[subprocess.Popen] = set()
        self.cancelled = False

    def check(self) -> None:
        if self.cancelled:
            raise Cancelled()

    def run(self, cmd: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        with self._lock:
            self.check()
            proc = subprocess.Popen(
                cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, errors="replace", env=env,
            )
            self._running.add(proc)
        try:
            out, err = proc.communicate()
        finally:
            with self._lock:
                self._running.discard(proc)
        # Ctrl-C in a terminal reaches the tools directly, sometimes before our own handler runs.
        if self.cancelled or proc.returncode == -signal.SIGINT:
            raise Cancelled()
        return subprocess.CompletedProcess(cmd, proc.returncode, out, err)

    def stop(self) -> None:
        with self._lock:
            self.cancelled = True
            for proc in self._running:
                proc.terminate()


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def write_text(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def cpu_generation(mcpu: str) -> int:
    digits = mcpu[len("apple-m"):] if mcpu.startswith("apple-m") else ""
    return int(digits) if digits.isdigit() else 0


def pick_runtime(mcpu: str) -> str:
    """The kit's runtime objects tuned for this Mac's chip, or for the newest older one."""
    root = os.path.join(KIT, "runtime_objs")
    have = [d for d in os.listdir(root) if cpu_generation(d)] if os.path.isdir(root) else []
    usable = [d for d in have if cpu_generation(d) <= max(1, cpu_generation(mcpu))]
    if not usable:
        raise BuildError("The Builder is incomplete (no runtime for this Mac). Download it again.")
    return os.path.join(root, max(usable, key=cpu_generation))


class Build:
    def __init__(self, args: argparse.Namespace, report: Reporter, procs: Processes):
        self.args = args
        self.report = report
        self.procs = procs
        self.work = os.path.abspath(args.work_dir)
        self.shards = os.path.join(self.work, "core_shards")
        self.glue = os.path.join(self.work, "m2_gen")
        self.stage = os.path.join(self.work, "stage")
        self.lifter = os.path.join(self.stage, "bo3_lift")
        self.dylib = os.path.join(self.work, DYLIB_NAME)
        self.stamp = os.path.join(self.work, ".build_stamp")
        self.game_exe = os.path.join(args.game_dir, "CoDBlkOps3.app", "Contents", "MacOS", "CoDBlkOps3_Exe")
        self.crossplay = args.crossplay
        self.exe_sha = self.mcpu = self.clang_id = self.lift_exe = ""

    # ---- 1. Checks -----------------------------------------------------------------------

    def prepare(self) -> None:
        self.report.step("Checking your game", 0.0)
        if any(c in path for path in (self.args.game_dir, self.work) for c in "\r\n"):
            # settings.ini has one setting per line: the rest of the name would become another one.
            raise BuildError("The path to the game or the build files contains a line break.\n"
                             "Rename the folder that has it, then try again.")
        if not os.path.isfile(self.game_exe):
            raise BuildError(f"Black Ops III was not found in {self.args.game_dir}.")
        free = shutil.disk_usage(self.work).free
        if free < MIN_FREE_BYTES:
            raise BuildError(f"The build needs about 3 GB of free disk space; {free / 1000**3:.1f} GB is free.")

        # A fresh stage each time: a stopped build must not leave half-written files behind.
        shutil.rmtree(self.stage, ignore_errors=True)
        os.makedirs(self.stage)
        os.makedirs(self.shards, exist_ok=True)
        if self.args.rebuild:
            shutil.rmtree(self.shards)
            shutil.rmtree(self.glue, ignore_errors=True)
            os.makedirs(self.shards)

        # A downloaded Builder is quarantined, and macOS refuses to run a quarantined tool even
        # when the app around it was approved.
        copy_plain(os.path.join(KIT, "bin", "bo3_lift"), self.lifter)

        with open(self.game_exe, "rb") as f:
            data = bytearray(f.read())
        self.exe_sha = hashlib.sha256(data).hexdigest()
        if self.exe_sha == STOCK_SHA256:
            sites = engine_patches.apply_patches(data, self.crossplay)
            self.report.log(f"Verified CoDBlkOps3_Exe; {sites} compatibility edits go into a private copy.")
        elif self.args.allow_unverified:
            self.crossplay = False
            self.report.log(f"Unverified CoDBlkOps3_Exe ({self.exe_sha}): building without Workshop and cross-play edits.")
        else:
            raise BuildError(
                "This copy of Black Ops III is modified or not the current macOS version.\n"
                "In Steam, open the game's Properties > Installed Files, choose \"Verify integrity of game files\", "
                f"then try again.\nCoDBlkOps3_Exe SHA-256 is {self.exe_sha}, expected {STOCK_SHA256}."
            )
        self.lift_exe = os.path.join(self.stage, "CoDBlkOps3_Exe.lift")
        with open(self.lift_exe, "wb") as f:
            f.write(data)

        self.report.step("Checking Apple's developer tools", 0.01)
        self.mcpu = detect_apple_mcpu()
        self.clang_id = self.procs.run(["clang", "--version"]).stdout.split("\n", 1)[0]
        self.probe_tools()
        self.report.log(f"{self.clang_id}; target {self.mcpu}")

    def probe_tools(self) -> None:
        """Translate and compile one instruction, to fail in a second instead of mid-build."""
        code, ll, obj = (os.path.join(self.stage, "probe" + ext) for ext in (".bin", ".ll", ".o"))
        with open(code, "wb") as f:
            f.write(b"\xc3")  # ret
        r = self.procs.run([self.lifter, "--raw", code, "0x100500000", "probe", "-o", ll, "--mcpu", self.mcpu])
        if r.returncode != 0:
            raise BuildError(f"The translator could not run on this Mac.\n{r.stderr.strip()}")
        r = self.procs.run(self.ir_command(ll, obj))
        if r.returncode != 0:
            raise BuildError(
                "Apple's developer tools are too old or not set up.\nUpdate them in System Settings > General > "
                f"Software Update, then try again.\n{r.stderr.strip()[:1500]}"
            )

    # ---- 2. The game's code --------------------------------------------------------------

    def ir_command(self, ll: str, obj: str) -> list[str]:
        return ["clang", "-arch", "arm64", f"-mcpu={self.mcpu}", MINOS, "-O2", "-Wno-override-module",
                "-x", "ir", "-c", ll, "-o", obj]

    def compile_cached(self, src: str, obj: str, cmd_for, extra_key: str = "") -> bool:
        """Compile unless `obj` was already made from the same input. True when it compiled.

        This is what lets a stopped build continue, and a changed option recompile only what
        it affects.
        """
        key = hashlib.sha256(
            "\n".join([self.clang_id, " ".join(cmd_for("", "")), extra_key, sha256_file(src)]).encode()
        ).hexdigest()
        key_path = obj + ".key"
        if os.path.isfile(obj) and read_text(key_path) == key:
            return False
        tmp = obj + ".tmp"
        r = self.procs.run(cmd_for(src, tmp))
        if r.returncode != 0:
            raise tool_error(f"Compiling {os.path.basename(src)}", r.stderr)
        os.replace(tmp, obj)
        write_text(key_path, key)
        return True

    def build_shard(self, name: str, lift_args: list[str]) -> bool:
        ll = os.path.join(self.shards, name + ".ll")
        try:
            r = self.procs.run([self.lifter, "--shard", self.lift_exe, *lift_args,
                                "--tso", "strict", "--mcpu", self.mcpu, "-o", ll])
            if r.returncode != 0:
                raise tool_error(f"Translating {name}", r.stderr)
            return self.compile_cached(ll, os.path.join(self.shards, name + ".o"), self.ir_command)
        finally:
            if os.path.exists(ll):
                os.remove(ll)

    def translate(self, start: float, end: float) -> None:
        wraps = [a for va in engine_patches.WRAP_VAS for a in ("--wrap-va", va)]
        jobs = [(f"shard_{i:03d}", [*CORE_RANGE, str(i), str(NUM_SHARDS), *wraps]) for i in range(NUM_SHARDS)]
        jobs.append(("shard_extra_44a", [*EXTRA_RANGE, "0", "1"]))
        workers = detect_workers()
        self.report.step("Translating the game to native Apple Silicon code", start)
        self.report.log(f"{len(jobs)} parts, {workers} at a time")

        t0 = time.monotonic()
        done = compiled = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(self.build_shard, name, lift_args) for name, lift_args in jobs]
            try:
                for f in concurrent.futures.as_completed(futures):
                    compiled += f.result()
                    done += 1
                    # Parts hold equal amounts of code, so the pace so far predicts the rest.
                    left = (time.monotonic() - t0) / done * (len(jobs) - done) if done > workers else None
                    self.report.progress(f"Translating the game: part {done} of {len(jobs)}",
                                         start + (end - start) * done / len(jobs), left)
            except BaseException:
                for f in futures:
                    f.cancel()
                self.procs.stop()
                raise
        self.report.log(f"{compiled} parts compiled, {done - compiled} reused, {time.monotonic() - t0:.0f} s")

    # ---- 3. The engine library -----------------------------------------------------------

    def link(self, start: float) -> None:
        self.report.step("Connecting the game to Metal, audio and Steam", start)
        env = dict(os.environ, BO3MAC_CACHE_DIR=self.work, BO3_GAME_DIR=self.args.game_dir)
        r = self.procs.run([sys.executable, "-B", os.path.join(KIT, "tools", "gen_m2_glue.py")], env=env)
        if r.returncode != 0:
            raise tool_error("Preparing the function tables", r.stdout + r.stderr)
        self.report.log(r.stdout.strip())

        include = os.path.join(KIT, "runtime")
        headers = "".join(sha256_file(os.path.join(include, h)) for h in ("cpu_state.h", "shim_helpers.h"))

        def c_command(src: str, obj: str) -> list[str]:
            return ["clang", "-arch", "arm64", MINOS, "-O2", "-DNDEBUG", f"-I{include}", "-c", src, "-o", obj]

        glue_objs = [os.path.join(self.glue, g + ".o") for g in GLUE_SOURCES]
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(GLUE_SOURCES)) as pool:
            list(pool.map(lambda o: self.compile_cached(o[:-2] + ".c", o, c_command, headers), glue_objs))

        self.report.step("Linking", start + 0.05)
        runtime = pick_runtime(self.mcpu)
        runtime_objs = [os.path.join(runtime, n) for n in read_text(os.path.join(runtime, "objects.txt")).split()]
        shard_objs = [os.path.join(self.shards, f"shard_{i:03d}.o") for i in range(NUM_SHARDS)]
        shard_objs.append(os.path.join(self.shards, "shard_extra_44a.o"))
        staged = os.path.join(self.stage, DYLIB_NAME)
        r = self.procs.run([
            "clang++", "-arch", "arm64", MINOS, "-dynamiclib", "-install_name", f"@rpath/{DYLIB_NAME}",
            *shard_objs, *runtime_objs, *glue_objs, *LINK_LIBS,
            *(a for fw in FRAMEWORKS for a in ("-framework", fw)), "-o", staged,
        ])
        if r.returncode != 0:
            raise tool_error("Linking the game", r.stderr)
        # bo3_loader reads the stamp next to the library to learn whether cross-play was built in,
        # so the old library goes before the new stamp arrives.
        if os.path.exists(self.dylib):
            os.remove(self.dylib)
        write_text(self.stamp, f"exe={self.exe_sha} mcpu={self.mcpu} crossplay={int(self.crossplay)}\n")
        os.replace(staged, self.dylib)

    # ---- 4. The app ----------------------------------------------------------------------

    def assemble(self) -> str:
        self.report.step("Putting BO3 Mac together", 0.95)
        app = os.path.join(self.stage, APP_NAME)
        shutil.copytree(os.path.join(KIT, "app", APP_NAME), app, symlinks=True, copy_function=copy_plain)
        engine = os.path.join(app, "Contents", "Resources", "engine")
        os.makedirs(engine)
        copy_plain(self.dylib, os.path.join(engine, DYLIB_NAME))
        copy_plain(self.stamp, os.path.join(engine, ".build_stamp"))
        self.procs.run(["xattr", "-cr", app])
        for target in (os.path.join(engine, DYLIB_NAME), app):
            r = self.procs.run(["codesign", "--force", "--deep", "--sign", "-", target])
            if r.returncode != 0:
                raise tool_error("Signing BO3 Mac for this Mac", r.stderr)
        return app

    def install(self, app: str) -> str:
        dest = os.path.abspath(self.args.app_dest)
        parent = os.path.dirname(dest)
        if parent == "/Applications" and not os.access(parent, os.W_OK):
            parent = os.path.join(os.path.expanduser("~"), "Applications")
            dest = os.path.join(parent, os.path.basename(dest))
        self.report.step(f"Installing in {parent}", 0.98)
        os.makedirs(parent, exist_ok=True)

        settings = {"game_dir": self.args.game_dir}
        if not self.args.discard_work:
            settings["cache_dir"] = self.work
        # ./install.sh and the Builder have their own work folders, but install in the same place.
        # The settings belong to the install: the app must play the game folder it was built from.
        with user_lock(".install.lock", self.procs.check):
            self.replace_app(app, parent, dest)
            save_settings(settings)
        return dest

    def replace_app(self, app: str, parent: str, dest: str) -> None:
        # The old app is replaced only once the new one is complete and next to it.
        incoming = os.path.join(parent, f".{os.path.basename(dest)}.new")
        outgoing = os.path.join(parent, f".{os.path.basename(dest)}.old")
        for leftover in (incoming, outgoing):
            shutil.rmtree(leftover, ignore_errors=True)
        had_old = os.path.lexists(dest)
        try:
            shutil.move(app, incoming)  # copies if the work folder is on another disk
            self.procs.check()  # from here on the install is completed
            if had_old:
                os.rename(dest, outgoing)
            try:
                os.rename(incoming, dest)
            except OSError:
                if had_old:
                    os.rename(outgoing, dest)
                raise
        except PermissionError as e:
            raise BuildError(
                f"macOS did not allow replacing {dest}.\nMove the old BO3 Mac to the Trash, or allow the Builder in "
                f"System Settings > Privacy & Security > App Management, then build again.\n{e}"
            )
        finally:
            shutil.rmtree(incoming, ignore_errors=True)
        shutil.rmtree(outgoing, ignore_errors=True)

    def discard_work(self) -> None:
        """Remove the build's own files, and the folder if nothing else is in it."""
        for d in (self.shards, self.glue, self.stage):
            shutil.rmtree(d, ignore_errors=True)
        for name in (DYLIB_NAME, ".build_stamp", "m2_def_g.txt", "m2_need_g.txt", ".lock"):
            try:
                os.remove(os.path.join(self.work, name))
            except FileNotFoundError:
                pass
        try:
            os.rmdir(self.work)
        except OSError:
            pass

    def run(self) -> str:
        os.makedirs(self.work, exist_ok=True)
        with open(os.path.join(self.work, ".lock"), "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise BuildError("Another build is already running.")
            self.prepare()
            self.translate(0.02, 0.85)
            self.link(0.86)
            dest = self.install(self.assemble())
            if self.args.discard_work:
                self.discard_work()
            else:
                shutil.rmtree(self.stage, ignore_errors=True)
        return dest


def copy_plain(src: str, dst: str) -> str:
    """Copy contents and the executable bit, without extended attributes.

    Not shutil.copyfile: on macOS it hands the quarantine flag on to the copy.
    """
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        shutil.copyfileobj(fin, fout, 1 << 20)
    os.chmod(dst, 0o755 if os.stat(src).st_mode & stat.S_IXUSR else 0o644)
    return dst


def settings_folder() -> str:
    folder = os.path.join(os.path.expanduser("~"), "Library", "Application Support", "bo3mac")
    os.makedirs(folder, exist_ok=True)
    return folder


@contextlib.contextmanager
def user_lock(name: str, check=lambda: None):
    """Hold a lock shared by everything of bo3mac this user runs. check raises to give up on it."""
    with open(os.path.join(settings_folder(), name), "a") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                check()
                time.sleep(0.1)
        check()
        yield


def save_settings(values: dict[str, str]) -> None:
    """Set keys in the settings.ini shared with BO3 Mac.app and the in-game overlay."""
    path = os.path.join(settings_folder(), "settings.ini")
    with user_lock(".settings.lock"):
        found = set()
        lines = []
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    key = line.split("=", 1)[0].strip()
                    if key in values:  # every copy of it: the readers use the last one
                        found.add(key)
                        line = f"{key}={values[key]}"
                    lines.append(line.rstrip("\n") + "\n")
        lines += [f"{k}={v}\n" for k, v in values.items() if k not in found]
        tmp = f"{path}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            f.writelines(lines)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)


def parse_args(argv: list[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Build BO3 Mac.app from your own copy of Black Ops III.")
    ap.add_argument("--game-dir", required=True, help='the "Call of Duty Black Ops III" folder')
    ap.add_argument("--work-dir", required=True, help="folder for build files (about 2 GB)")
    ap.add_argument("--app-dest", default=f"/Applications/{APP_NAME}", help="where to put the finished app")
    ap.add_argument("--no-crossplay", dest="crossplay", action="store_false",
                    help="keep the stock macOS v98 network version")
    ap.add_argument("--rebuild", action="store_true", help="recompile everything")
    ap.add_argument("--allow-unverified", action="store_true", help="accept a modified CoDBlkOps3_Exe")
    ap.add_argument("--discard-work", action="store_true", help="remove the build files when done")
    ap.add_argument("--events", action="store_true",
                    help="report as JSON lines, and stop when standard input closes")
    args = ap.parse_args(argv)
    args.game_dir = os.path.abspath(os.path.expanduser(args.game_dir))
    return args


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    report = Reporter(args.events)
    procs = Processes()
    for sig in (signal.SIGINT, signal.SIGTERM):
        # From a thread: the handler interrupts the main thread, which may hold the lock.
        signal.signal(sig, lambda *_: threading.Thread(target=procs.stop).start())
    if args.events:
        # The Builder holds the other end: if it quits or crashes, the compilers must not run on.
        def watch_parent() -> None:
            while os.read(0, 4096):
                pass
            procs.stop()
        threading.Thread(target=watch_parent, daemon=True).start()

    try:
        report.done(Build(args, report, procs).run())
        return 0
    except Cancelled:
        report.cancelled()
        return 130
    except (BuildError, engine_patches.PatchMismatch) as e:
        report.failed(str(e))
    except OSError as e:
        report.failed(f"The build stopped: {e.strerror or e}.\n{e}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
