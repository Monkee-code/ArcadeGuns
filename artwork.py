"""Pictures for the game cards.

A card shows the first of these that exists:
  art/<id>.png (or .jpg, .jpeg, .webp)   your own picture
  art/captured/<id>.png                  the game's title screen, captured by running it (Menu > Capture title screens)
  art/libretro/<id>.png                  downloaded from the libretro thumbnails (Menu > Download pictures)

A game's "libretro" names in launcher.json are "<repository>/<file name>" in github.com/libretro-thumbnails,
for example "MAME/Cisco Heat". For each name, its title screen is tried first, then a snap, then the flyer.
"""
from __future__ import annotations

import ctypes
import io
import json
import os
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path

import steam

LIBRETRO = "https://raw.githubusercontent.com/libretro-thumbnails/{repo}/master/{kind}/{name}.png"
KINDS = ("Named_Titles", "Named_Snaps", "Named_Boxarts")
OWN_EXTS = (".png", ".jpg", ".jpeg", ".webp")
PNG = b"\x89PNG\r\n\x1a\n"


# What the cards show, the Menu's "Pictures" choice: the best there is (yours, then a title screen, then downloaded
# art), only the title cards, only the downloaded art, or only the captured title screens.
STYLES = ("best", "titles", "downloaded", "captured")
STYLE_NAMES = {"best": "best available", "titles": "titles only", "downloaded": "downloaded art",
               "captured": "title screens"}


def find_art(art_dir: Path, game_id: str, style: str = "best") -> Path | None:
    """The picture for a game's card in that style; None: its title card."""
    if style == "titles":
        return None
    if style in ("downloaded", "captured"):
        p = art_dir / ("libretro" if style == "downloaded" else "captured") / f"{game_id}.png"
        return p if p.is_file() else None
    for ext in OWN_EXTS:
        p = art_dir / f"{game_id}{ext}"
        if p.is_file():
            return p
    for sub in ("captured", "libretro"):
        p = art_dir / sub / f"{game_id}.png"
        if p.is_file():
            return p
    return None


def libretro_urls(names: list) -> list:
    urls = []
    for full in names:
        repo, _, name = full.partition("/")
        for kind in KINDS:
            urls.append(LIBRETRO.format(repo=urllib.parse.quote(repo), kind=kind, name=urllib.parse.quote(name)))
    return urls


def _get(url: str) -> bytes | None:
    req = urllib.request.Request(url, headers={"User-Agent": "ArcadeGuns"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.read()
    except OSError:
        return None


def _fetch(url: str) -> bytes | None:
    data = _get(url)
    return data if data and data.startswith(PNG) else None


def download_libretro(art_dir: Path, game_id: str, names: list, fetch=_fetch) -> Path | None:
    """The first of the game's libretro pictures that exists, saved as art/libretro/<id>.png."""
    for url in libretro_urls(names):
        data = fetch(url)
        if data:
            out = art_dir / "libretro" / f"{game_id}.png"
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp = out.with_suffix(".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, out)
            return out
    return None


def download_steam(art_dir: Path, game_id: str, appid: int, fetch=_get) -> Path | None:
    """The banner of its Steam page, saved where the other downloaded pictures are."""
    import pygame
    try:
        info = json.loads(fetch(steam.DETAILS.format(appid)) or b"{}")[str(appid)]["data"]
        image = pygame.image.load(io.BytesIO(fetch(info["header_image"]) or b""), "header.jpg")
    except (ValueError, KeyError, TypeError, pygame.error):
        return None
    out = art_dir / "libretro" / f"{game_id}.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    pygame.image.save(image, str(out))
    return out


# ---------------------------------------------------------------------------
# Capturing a running game's window (Windows)


class _PROCESSENTRY32(ctypes.Structure):
    _fields_ = [("dwSize", ctypes.c_ulong), ("cntUsage", ctypes.c_ulong), ("th32ProcessID", ctypes.c_ulong),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", ctypes.c_ulong),
                ("cntThreads", ctypes.c_ulong), ("th32ParentProcessID", ctypes.c_ulong),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", ctypes.c_ulong), ("szExeFile", ctypes.c_char * 260)]


def process_tree(root_pid: int) -> set:
    """root_pid and every process started under it (TeknoParrot and the ports start the game as a child)."""
    k32 = ctypes.windll.kernel32
    k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    snap = k32.CreateToolhelp32Snapshot(2, 0)
    parent = {}
    try:
        e = _PROCESSENTRY32()
        e.dwSize = ctypes.sizeof(e)
        ok = k32.Process32First(ctypes.c_void_p(snap), ctypes.byref(e))
        while ok:
            parent[e.th32ProcessID] = e.th32ParentProcessID
            ok = k32.Process32Next(ctypes.c_void_p(snap), ctypes.byref(e))
    finally:
        k32.CloseHandle(ctypes.c_void_p(snap))
    tree, grew = {root_pid}, True
    while grew:
        grew = False
        for pid, ppid in parent.items():
            if ppid in tree and pid not in tree and pid != ppid:
                tree.add(pid)
                grew = True
    return tree


def game_window(pids: set):
    """The biggest visible window of those processes, or None."""
    u32 = ctypes.windll.user32
    best = [None, 0]

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def each(hwnd, _):
        if not u32.IsWindowVisible(ctypes.c_void_p(hwnd)):
            return True
        pid = ctypes.c_ulong()
        u32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
        if pid.value in pids:
            r = (ctypes.c_long * 4)()
            u32.GetClientRect(ctypes.c_void_p(hwnd), r)
            area = r[2] * r[3]
            if area > best[1]:
                best[:] = [hwnd, area]
        return True

    u32.EnumWindows(each, None)
    return best[0] if best[1] >= 320 * 200 else None


class _BMI(ctypes.Structure):
    _fields_ = [("biSize", ctypes.c_ulong), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                ("biPlanes", ctypes.c_ushort), ("biBitCount", ctypes.c_ushort), ("biCompression", ctypes.c_ulong),
                ("biSizeImage", ctypes.c_ulong), ("x", ctypes.c_long), ("y", ctypes.c_long),
                ("used", ctypes.c_ulong), ("imp", ctypes.c_ulong)]


def _copy(hwnd, w: int, h: int, fill) -> bytes:
    """Runs fill(memory_dc) on a w x h bitmap and returns its pixels (BGRA, top row first)."""
    u32, g32 = ctypes.windll.user32, ctypes.windll.gdi32
    g32.CreateCompatibleDC.restype = g32.CreateCompatibleBitmap.restype = ctypes.c_void_p
    u32.GetDC.restype = ctypes.c_void_p
    wdc = u32.GetDC(ctypes.c_void_p(hwnd))
    dc = g32.CreateCompatibleDC(ctypes.c_void_p(wdc))
    bmp = g32.CreateCompatibleBitmap(ctypes.c_void_p(wdc), w, h)
    try:
        g32.SelectObject(ctypes.c_void_p(dc), ctypes.c_void_p(bmp))
        fill(dc)
        bmi = _BMI(ctypes.sizeof(_BMI), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        buf = ctypes.create_string_buffer(w * h * 4)
        g32.GetDIBits(ctypes.c_void_p(dc), ctypes.c_void_p(bmp), 0, h, buf, ctypes.byref(bmi), 0)
        return buf.raw
    finally:
        g32.DeleteObject(ctypes.c_void_p(bmp))
        g32.DeleteDC(ctypes.c_void_p(dc))
        u32.ReleaseDC(ctypes.c_void_p(hwnd), ctypes.c_void_p(wdc))


def on_top(hwnd, origin, w: int, h: int) -> bool:
    """Whether the window is what shows at its centre and near its corners (nothing else covers it)."""
    u32 = ctypes.windll.user32
    u32.WindowFromPoint.restype = u32.GetAncestor.restype = ctypes.c_void_p
    for fx, fy in ((0.5, 0.5), (0.1, 0.1), (0.9, 0.1), (0.1, 0.9), (0.9, 0.9)):
        x, y = origin[0] + int(w * fx), origin[1] + int(h * fy)
        under = u32.WindowFromPoint(ctypes.c_longlong((y << 32) | (x & 0xFFFFFFFF)))
        if not under or u32.GetAncestor(ctypes.c_void_p(under), 2) != hwnd:  # GA_ROOT
            return False
    return True


def grab(hwnd) -> tuple | None:
    """(width, height, BGRA bytes) of the game window's picture, or None.

    The window is asked to draw itself (PrintWindow), which works whatever is in front of it. Some games draw
    straight to the screen and give a black picture that way; for those the screen is copied instead, but only
    when the game's window is the one showing there, so nothing else on the screen is ever taken.
    """
    u32, g32 = ctypes.windll.user32, ctypes.windll.gdi32
    try:
        u32.SetProcessDPIAware()
    except AttributeError:
        pass
    u32.SetForegroundWindow(ctypes.c_void_p(hwnd))
    time.sleep(0.4)
    r = (ctypes.c_long * 4)()
    u32.GetClientRect(ctypes.c_void_p(hwnd), r)
    w, h = r[2], r[3]
    if w < 64 or h < 64:
        return None
    drawn = _copy(hwnd, w, h, lambda dc: u32.PrintWindow(ctypes.c_void_p(hwnd), ctypes.c_void_p(dc), 3))
    if not mostly_black(drawn):
        return w, h, drawn
    pt = (ctypes.c_long * 2)(0, 0)
    u32.ClientToScreen(ctypes.c_void_p(hwnd), pt)
    if not on_top(hwnd, (pt[0], pt[1]), w, h):
        return None
    u32.GetDC.restype = ctypes.c_void_p
    screen = u32.GetDC(None)
    try:
        shown = _copy(hwnd, w, h, lambda dc: g32.BitBlt(ctypes.c_void_p(dc), 0, 0, w, h, ctypes.c_void_p(screen),
                                                        pt[0], pt[1], 0x00CC0020))  # SRCCOPY
    finally:
        u32.ReleaseDC(None, ctypes.c_void_p(screen))
    return (w, h, shown) if on_top(hwnd, (pt[0], pt[1]), w, h) else None


def mostly_black(bgra: bytes) -> bool:
    step = max(1, len(bgra) // 4 // 4000) * 4
    sample = [bgra[i] + bgra[i + 1] + bgra[i + 2] for i in range(0, len(bgra) - 3, step)]
    return sum(sample) / max(1, 3 * len(sample)) < 12


def in_front(pid: int) -> bool:
    """Whether the window with the focus belongs to pid or a process it started."""
    u32 = ctypes.windll.user32
    u32.GetForegroundWindow.restype = ctypes.c_void_p
    owner = ctypes.c_ulong()
    u32.GetWindowThreadProcessId(ctypes.c_void_p(u32.GetForegroundWindow()), ctypes.byref(owner))
    return owner.value in process_tree(pid)


def capture_process(pid: int) -> tuple | None:
    hwnd = game_window(process_tree(pid))
    return grab(hwnd) if hwnd else None


def kill_tree(pid: int) -> None:
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def kill_tree_async(pid: int) -> subprocess.Popen:
    """Like kill_tree, without waiting: the caller watches the game's process instead."""
    return subprocess.Popen(["taskkill", "/PID", str(pid), "/T", "/F"], stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def key_down(vk: int) -> bool:
    """Whether a key is down right now, whichever window has the keyboard (so Esc reaches the launcher while a
    game is in front)."""
    try:
        return bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)
    except AttributeError:  # not Windows
        return False
