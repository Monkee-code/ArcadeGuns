"""CRT-Royale on the games made for CRT screens, always flat: a curved picture would put every shot off its mark.

RetroArch has the shader itself (emusetup.retroarch). The other programs get it from ReShade: its DLL goes beside the
program under the name of the graphics library the program loads, with settings pointing at the one shared copy of the
shader in Emulators/ReShade. Turning the filter off takes the DLL away again; a DLL that isn't ours is never touched.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

PRESET = "ArcadeGunsCRT.ini"


def thickness(screen_height: int, lines: int) -> int:
    """How many screen pixels one of the game's picture lines takes."""
    return max(1, round(screen_height / max(1, lines)))


def _is_reshade(dll: Path) -> bool:
    try:
        return b"crosire" in dll.read_bytes()
    except OSError:
        return False


def apply(exe_dir: Path, reshade: Path, opts: dict | None, on: bool, screen_height: int) -> bool:
    """opts: {"dll": "opengl32.dll", "lines": 240}, with "bits": 32 for a 32-bit program and "dir" when the program
    that draws is in a folder below. Returns whether the filter will be there."""
    dll_name = (opts or {}).get("dll")
    if not dll_name:
        return False
    exe_dir = exe_dir / opts.get("dir", "")
    dll, ours = exe_dir / dll_name, reshade / f"ReShade{opts.get('bits', 64)}.dll"
    if dll.exists() and not _is_reshade(dll):
        return False
    if not on or not opts.get("lines") or not ours.is_file():
        dll.unlink(missing_ok=True)
        return False
    if not dll.exists() or dll.stat().st_size != ours.stat().st_size:
        shutil.copyfile(ours, dll)
    try:
        shaders = os.path.relpath(reshade / "Shaders", exe_dir)
    except ValueError:  # another drive
        shaders = str(reshade / "Shaders")
    (exe_dir / "ReShade.ini").write_text(
        f"[GENERAL]\nEffectSearchPaths={shaders}\nTextureSearchPaths={shaders}\nPresetPath=.\\{PRESET}\n"
        "PerformanceMode=1\n\n[OVERLAY]\nTutorialProgress=4\nShowClock=0\nShowFPS=0\n", encoding="utf-8")
    (exe_dir / PRESET).write_text(
        "Techniques=CRT_Royale@crt-royale.fx\nTechniqueSorting=CRT_Royale@crt-royale.fx\n\n[crt-royale.fx]\n"
        f"geom_mode_runtime=0\nborder_size=0.000000\nscanline_thickness={thickness(screen_height, opts['lines'])}\n", encoding="utf-8")
    return True
