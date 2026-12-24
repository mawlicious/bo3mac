#!/usr/bin/env python3
"""Byte edits and wrapped functions the ARM64 build applies to a private copy of CoDBlkOps3_Exe.

The player's own executable is only ever read: build_game.py lifts every shard from the
patched copy this module produces, so no edit depends on which shard a function lands in.
"""
from __future__ import annotations

# Core BO3 functions wrapped by runtime/workshop_mac.c (emitted as orig_g_<va>).
WRAP_VAS = [
    "0x100e09aa9",  # HKAI_InitMapData (native Havok nav conversion wrapper)
    "0x101345b12",  # DB_FindXAssetHeader (Roulette V2 script callback fix)
    "0x100f16d9a",  # Com_GetBuildIntField (Mac! compatibility probe)
]

# Always-on Workshop mods & custom maps fixes (applied in both cross-play and stock v98 modes).
# Engine patch offsets follow upstream BO3MacFix (InvoxiPlayGames).
WORKSHOP_PATCHES = [
    # Scr_ErrorInternal: Aspyr forces all GSC script errors to be fatal (1 -> 0); Windows treats non-fatal errors as non-fatal.
    (0x11a2392, "01",         "00",         "Scr_ErrorInternal non-fatal (g_1011a2292)"),
    # Lua_CmdParseArgs: early ret prevents crashes in Workshop mods parsing Lua commands.
    (0x1408cf9, "55",         "c3",         "Lua_CmdParseArgs crash fix (g_101408cf9)"),
    # load_workshop_texture: Aspyr's PNG->texture loader crashes on Workshop previews; return NULL cleanly.
    (0x0e4a26c, "554889e5",   "31c0c390",   "load_workshop_texture -> NULL (g_100e4a26c)"),
    # HKAI_InitMapData: force strcmp(mapname, "cp_mi_cairo_infection2") -> 0 (matching upstream BO3MacFix)
    # so every map uses Aspyr's two-file disk .hkt load path compatible with converted custom nav files.
    (0x0e09f68, "e82bdd8100", "b800000000", "HKAI_InitMapData DemonWithinCheck -> 0 (g_100e09aa9)"),
]

# Optional Windows v100 online cross-play & 30s join timeout patches.
CROSSPLAY_PATCHES = [
    # 24x wire protocol version 0x4862 (18530) -> 0x4864 (18532)
    (0x0e078e4, "6248",     "6448",     "protocol 0x4862->0x4864 (g_100e07879)"),
    (0x0e181d3, "6248",     "6448",     "protocol 0x4862->0x4864 (g_100e17e98)"),
    (0x0e83e4e, "6248",     "6448",     "protocol 0x4862->0x4864 (g_100e83cb0)"),
    (0x0eb8389, "6248",     "6448",     "protocol 0x4862->0x4864 (g_100eb8310)"),
    (0x0eb91a9, "6248",     "6448",     "protocol 0x4862->0x4864 (g_100eb90d9)"),
    (0x0f988a0, "6248",     "6448",     "protocol 0x4862->0x4864 (g_100f987fe)"),
    (0x104e0cb, "6248",     "6448",     "protocol 0x4862->0x4864 (g_10104e0b9)"),
    (0x105973d, "6248",     "6448",     "protocol 0x4862->0x4864 (g_10105965d)"),
    (0x1059844, "6248",     "6448",     "protocol 0x4862->0x4864 (g_10105965d)"),
    (0x105c368, "6248",     "6448",     "protocol 0x4862->0x4864 (g_10105c2a0)"),
    (0x105c5dc, "6248",     "6448",     "protocol 0x4862->0x4864 (g_10105c451)"),
    (0x11f7c3e, "6248",     "6448",     "protocol 0x4862->0x4864 (g_1011f7b98)"),
    (0x11f7c43, "6248",     "6448",     "protocol 0x4862->0x4864 (g_1011f7b98)"),
    (0x11f7c49, "6248",     "6448",     "protocol 0x4862->0x4864 (g_1011f7b98)"),
    (0x120b547, "6248",     "6448",     "protocol 0x4862->0x4864 (g_10120b4b2)"),
    (0x120b56a, "6248",     "6448",     "protocol 0x4862->0x4864 (g_10120b4b2)"),
    (0x123244c, "6248",     "6448",     "protocol 0x4862->0x4864 (g_1012321fd)"),
    (0x126f78c, "6248",     "6448",     "protocol 0x4862->0x4864 (g_10126f750)"),
    (0x126f897, "6248",     "6448",     "protocol 0x4862->0x4864 (g_10126f86f)"),
    (0x126f8bc, "6248",     "6448",     "protocol 0x4862->0x4864 (g_10126f86f)"),
    (0x126f90d, "6248",     "6448",     "protocol 0x4862->0x4864 (g_10126f86f)"),
    (0x126f96f, "6248",     "6448",     "protocol 0x4862->0x4864 (g_10126f921)"),
    (0x12d35da, "6248",     "6448",     "protocol 0x4862->0x4864 (g_1012d3542)"),
    (0x13b5c1d, "6248",     "6448",     "protocol 0x4862->0x4864 (g_1013b5bdb)"),
    # Lua_CoD_LuaCall_GetProtocolVersion IEEE float 18530 -> 18532
    (0x0e1fcab, "00c49046", "00c89046", "Lua protocol float 18530->18532 (g_100e1fca0)"),
    # LPC_GetRemoteManifest online manifest category 0x514 -> 0x528
    (0x0ea8c0a, "14050000", "28050000", "LPC manifest category 0x514->0x528 (g_100ea8b0c)"),
    # LobbyHostMsg_SendJoinRequest changelist call -> mov eax, 0x00d3fc12
    (0x1232458, "e8c046ceff", "b812fcd300", "JoinRequest changelist 0x00d3fc12 (g_1012321fd)"),
    # Lobby join-info timeout default 10000 -> 30000 ms
    (0x1315ffc, "10270000", "30750000", "Lobby join-info timeout 10000->30000ms (g_101315623)"),
]


class PatchMismatch(Exception):
    """The executable does not hold the bytes a patch expects to replace."""


def apply_patches(data: bytearray, crossplay: bool) -> int:
    """Patch `data` in place and return the number of edited sites.

    Every site is checked before the first byte changes, so a mismatch leaves `data` untouched.
    """
    patches = WORKSHOP_PATCHES + (CROSSPLAY_PATCHES if crossplay else [])
    for off, old_hex, new_hex, desc in patches:
        old = bytes.fromhex(old_hex)
        if len(old) != len(bytes.fromhex(new_hex)):
            raise ValueError(f"patch changes length: {desc}")
        cur = bytes(data[off : off + len(old)])
        if cur != old:
            raise PatchMismatch(f"Byte mismatch at 0x{off:x} ({desc}): got {cur.hex()}, expected {old_hex}")
    for off, _, new_hex, _ in patches:
        new = bytes.fromhex(new_hex)
        data[off : off + len(new)] = new
    return len(patches)
