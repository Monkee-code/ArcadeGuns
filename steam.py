"""Games bought on Steam: whether one is on this PC, and starting it and knowing when it ends.

Steam starts the game itself, so there is no process of ours to watch: the game runs while a program from its own
folder does. Nothing here logs in, buys, installs or changes anything in Steam.
"""
from __future__ import annotations

import ctypes
import os
import re
import subprocess
import time
from pathlib import Path

STORE = "https://store.steampowered.com/app/{}/"
DETAILS = "https://store.steampowered.com/api/appdetails?appids={}&filters=basic&cc=us"  # some are listed in a few countries only


def steam_dir() -> Path | None:
    if os.name != "nt":
        return None
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            d = Path(str(winreg.QueryValueEx(k, "SteamPath")[0]))
    except OSError:
        return None
    return d if (d / "steam.exe").is_file() else None


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def game_dir(appid: int, steam: Path | None) -> Path | None:
    """Where Steam put the game, or None when it isn't (completely) installed."""
    if not steam:
        return None
    libs = [steam] + [Path(p.replace("\\\\", "\\"))
                      for p in re.findall(r'"path"\s+"([^"]+)"', _read(steam / "steamapps" / "libraryfolders.vdf"))]
    for lib in libs:
        text = _read(lib / "steamapps" / f"appmanifest_{appid}.acf")
        name = re.search(r'"installdir"\s+"([^"]+)"', text)
        flags = re.search(r'"StateFlags"\s+"(\d+)"', text)
        if name and flags and int(flags.group(1)) & 4:  # 4: fully installed
            d = lib / "steamapps" / "common" / name.group(1)
            if d.is_dir():
                return d.resolve()
    return None


def running_in(folder: Path) -> list:
    """The ids of the programs that run from that folder."""
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.restype = ctypes.c_void_p
    ids, size = (ctypes.c_ulong * 8192)(), ctypes.c_ulong()
    k32.K32EnumProcesses(ids, ctypes.sizeof(ids), ctypes.byref(size))
    root = os.path.normcase(str(folder)).rstrip("\\") + "\\"
    out = []
    for pid in ids[:size.value // 4]:
        h = k32.OpenProcess(0x1000, False, pid)  # only to ask its name
        if not h:
            continue
        buf, n = ctypes.create_unicode_buffer(1024), ctypes.c_ulong(1024)
        ok = k32.QueryFullProcessImageNameW(ctypes.c_void_p(h), 0, buf, ctypes.byref(n))
        k32.CloseHandle(ctypes.c_void_p(h))
        if ok and os.path.normcase(buf.value).startswith(root):
            out.append(pid)
    return out


def _stop_game(pid, folder, since):
    """Check identity and stop via the same handle, even if Windows reuses a PID."""
    k = ctypes.windll.kernel32
    k.OpenProcess.restype = ctypes.c_void_p
    h = ctypes.c_void_p(k.OpenProcess(0x1001, False, pid))  # query limited information + terminate
    if not h:
        return False
    try:
        path, n = ctypes.create_unicode_buffer(32768), ctypes.c_ulong(32768)
        times = [ctypes.c_ulonglong() for _ in range(4)]
        if not k.GetProcessTimes(h, *(ctypes.byref(t) for t in times)):
            return False
        if times[0].value < since or not k.QueryFullProcessImageNameW(h, 0, path, ctypes.byref(n)):
            return False
        if not Path(path.value).is_relative_to(folder):
            return False
        return bool(k.TerminateProcess(h, 1))
    finally:
        k.CloseHandle(h)


class SteamRun:
    """A game Steam starts, looking like the subprocess.Popen the launcher keeps for every other game."""

    START = 180.0  # seconds Steam gets: it may start up, update or ask something first
    GONE = 3.0  # a game may restart itself: it has ended when nothing of it ran for this long

    def __init__(self, appid: int, folder: Path, steam: Path, running=running_in, now=time.monotonic, popen=subprocess.Popen):
        self.folder, self.running, self.now = folder, running, now
        self.started = self.looked = self.last = now()
        self.pid, self.returncode = 0, None
        if running(folder):
            raise OSError("A program in this Steam game folder is already running")
        self.log = steam / "logs" / "gameprocess_log.txt"
        try:
            self.offset = self.log.stat().st_size
        except FileNotFoundError:
            self.offset = 0
        except OSError:
            self.offset = None
        self.appid = int(appid)
        self.since = time.time_ns() // 100 + 116444736000000000  # Windows FILETIME
        popen([str(steam / "steam.exe"), "-applaunch", str(appid)], cwd=str(steam))

    def poll(self) -> int | None:
        t = self.now()
        if self.returncode is None and t - self.looked >= 1.0:
            self.looked = t
            pids = self.running(self.folder)
            if pids:
                self.pid, self.last = pids[0], t
            elif t - self.last >= (self.GONE if self.pid else self.START):
                self.returncode = 0
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def _tracked(self):
        """Only Steam's own new records for this app can authorize a stop."""
        if self.offset is None:
            return set()
        pids = set()
        try:
            with self.log.open("rb") as f:
                f.seek(self.offset)
                for raw in f:
                    line = raw.decode("utf-8", "replace")
                    if f"Remove {self.appid} from running list" in line:
                        return set()  # a later launch belongs to someone else
                    m = re.search(rf"\bAppID {self.appid} (adding|no longer tracking) PID (\d+)\b", line)
                    if m:
                        pid = int(m[2])
                        if m[1] == "adding":
                            pids.add(pid)
                        else:
                            pids.discard(pid)
        except OSError:
            return set()
        return pids

    def close(self):
        if self.returncode is not None:
            return True
        tracked = self._tracked()
        live = self.running(self.folder)
        stopped = [_stop_game(pid, self.folder, self.since) for pid in live if pid in tracked]
        self.returncode = 0
        return bool(stopped) and all(stopped)
