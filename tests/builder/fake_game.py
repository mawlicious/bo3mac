#!/usr/bin/env python3
"""Write a stand-in for the game: a Mach-O with CoDBlkOps3_Exe's layout and none of its code.

Segments, sections and all 59,804 function starts come from manifests/bo3_manifest.json. Every
function just returns, except those tools/engine_patches.py edits: there, harmless instructions
hold the bytes each edit expects at its real offset. That is enough to run the whole build.

Usage: fake_game.py DIR      Creates DIR/Call of Duty Black Ops III and prints its path.
"""
import bisect
import json
import os
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import engine_patches

BASE = 0x100000000
LONG_NOP = bytes.fromhex("660f1f840000000000")


def uleb128(n):
    out = bytearray()
    while True:
        n, low = n >> 7, n & 0x7F
        out.append(low | (0x80 if n else 0))
        if not n:
            return bytes(out)


def fake_exe():
    with open(os.path.join(ROOT, "manifests", "bo3_manifest.json")) as f:
        manifest = json.load(f)
    segments = manifest["segments"]
    starts = sorted(manifest["functions"])
    data = bytearray(max(s["fileoff"] + s["filesize"] for s in segments))

    text = manifest["sections"]["__TEXT,__text"]
    ends = starts[1:] + [text["addr"] + text["size"]]
    for start, end in zip(starts, ends):
        rest = end - start - 1
        data[start - BASE : end - BASE] = b"\xc3" + LONG_NOP * (rest // len(LONG_NOP)) + b"\x90" * (rest % len(LONG_NOP))
    sites = sorted(engine_patches.WORKSHOP_PATCHES + engine_patches.CROSSPLAY_PATCHES)
    end_of = {}
    for off, old_hex, _, _ in sites:
        old = bytes.fromhex(old_hex)
        func = starts[bisect.bisect_right(starts, BASE + off) - 1] - BASE
        pos = end_of.get(func, func)
        if old[0] in (0x55, 0xE8):    # a whole instruction: push rbp..., or a call
            code = old + (b"\x5d" if old[0] == 0x55 else b"")
        else:                         # the immediate of "mov eax, imm32"
            off, code = off - 1, b"\xb8" + old.ljust(4, b"\0")
        data[pos:off] = b"\x90" * (off - pos)
        code += b"\xc3"
        data[off : off + len(code)] = code
        end_of[func] = off + len(code) - 1  # the next edit in this function replaces the ret
        end = ends[starts.index(BASE + func)] - BASE
        data[off + len(code) : end] = b"\x90" * (end - off - len(code))

    commands = []
    for seg in segments:
        sections = [s for s in manifest["sections"].values() if s["seg"] == seg["name"]]
        cmd = struct.pack("<II16sQQQQiiII", 0x19, 72 + 80 * len(sections), seg["name"].encode(), seg["vmaddr"],
                          seg["vmsize"], seg["fileoff"], seg["filesize"], seg["maxprot"], seg["initprot"],
                          len(sections), 0)
        for s in sections:
            cmd += struct.pack("<16s16sQQIIIIIIII", s["sect"].encode(), s["seg"].encode(), s["addr"], s["size"],
                               s["offset"], 0, 0, 0, s["flags"], 0, s["reserved2"], 0)
        commands.append(cmd)
    deltas = b"".join(uleb128(b - a) for a, b in zip([BASE] + starts, starts)) + b"\0"
    linkedit = segments[-1]["fileoff"]
    data[linkedit : linkedit + len(deltas)] = deltas
    commands.append(struct.pack("<IIII", 0x26, 16, linkedit, len(deltas)))  # LC_FUNCTION_STARTS
    body = b"".join(commands)
    header = struct.pack("<IiiIIIII", 0xFEEDFACF, 0x01000007, 3, 2, len(commands), len(body), 0, 0)
    data[: len(header) + len(body)] = header + body
    return bytes(data)


def write_fake_game(parent):
    game = os.path.join(parent, "Call of Duty Black Ops III")
    macos = os.path.join(game, "CoDBlkOps3.app", "Contents", "MacOS")
    os.makedirs(macos, exist_ok=True)
    with open(os.path.join(macos, "CoDBlkOps3_Exe"), "wb") as f:
        f.write(fake_exe())
    return game


if __name__ == "__main__":
    print(write_fake_game(sys.argv[1]))
