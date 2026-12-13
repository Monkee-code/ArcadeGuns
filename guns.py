"""The light guns: which device is which, and what each one is doing, read with Windows raw input.

A GUN4IR gun in mouse/keyboard mode is a mouse and a keyboard, not a joystick, so SDL can't tell two guns apart
and stops seeing them once a game has the focus. Raw input with RIDEV_INPUTSINK does both: every report names its
device, and the reports keep coming while another program is in front. That is how the quit combo still works
while a game runs, and how the calibration screen shows each gun's own crosshair.

GUN4IR's firmware is flashed for player 1 to 4, and each player number has its own USB product id (the GUN4IR
package's Drivers/arduino.inf): Pro Micro P1-P4 = 2341:8042-8045, Micro P1-P4 = 2341:8046-8049. A gun is known by
that id when it has one, else by its device path, never by the order Windows lists the devices in.
"""
from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass, field

GUN4IR_VID = 0x2341
GUN4IR_PLAYERS = {0x8042: 1, 0x8043: 2, 0x8044: 3, 0x8045: 4, 0x8046: 1, 0x8047: 2, 0x8048: 3, 0x8049: 4}
GUN4IR_BOARDS = {0x8042: "Pro Micro", 0x8046: "Micro"}

MOUSE_BUTTONS = ("Trigger / left", "A / right", "B / middle", "Button 4", "Button 5")
BUTTON_NAMES = ("Left click", "Right click", "Middle click", "Button 4", "Button 5")
ABS_MAX = 65535


def parse_ids(path: str) -> tuple[int | None, int | None]:
    m = re.search(r"VID_([0-9A-Fa-f]{4}).*?PID_([0-9A-Fa-f]{4})", path or "")
    return (int(m.group(1), 16), int(m.group(2), 16)) if m else (None, None)


def gun4ir_player(vid, pid) -> int | None:
    return GUN4IR_PLAYERS.get(pid) if vid == GUN4IR_VID else None


def device_id(path: str) -> str:
    """What a binding or a player slot stores: 'VID_2341&PID_8042' for a GUN4IR gun (its mouse and its keyboard
    are one gun), else the device path itself."""
    vid, pid = parse_ids(path)
    if gun4ir_player(vid, pid):
        return f"VID_{vid:04X}&PID_{pid:04X}"
    return path


def device_label(dev_id: str) -> str:
    vid, pid = parse_ids(dev_id)
    p = gun4ir_player(vid, pid)
    if p:
        board = "Pro Micro" if pid <= 0x8045 else "Micro"
        return f"GUN4IR P{p} ({board})"
    if vid is not None:
        return f"Mouse {vid:04X}:{pid:04X}"
    return "Mouse"


@dataclass
class Gun:
    """One device as raw input sees it. x and y are 0..1 across the main screen once it has pointed somewhere."""
    id: str
    paths: set = field(default_factory=set)
    x: float | None = None
    y: float | None = None
    buttons: set = field(default_factory=set)  # 0 left .. 4 button 5
    keys: set = field(default_factory=set)  # Windows virtual-key codes held
    absolute: bool = False  # it reports positions, as a light gun does (a desk mouse moves by steps)
    seen: float = 0.0

    @property
    def label(self) -> str:
        return device_label(self.id)

    @property
    def player(self) -> int | None:
        return gun4ir_player(*parse_ids(self.id))


class GunState:
    """What the guns are doing; filled by RawInput's thread or, in tests, by hand."""

    def __init__(self):
        self.lock = threading.Lock()
        self.guns: dict[str, Gun] = {}
        self.events: list = []  # ("down", gun id, ("mouse", 0), (x, y) or None), ... for the setup and gun check

    def gun(self, dev_id: str) -> Gun:
        g = self.guns.get(dev_id)
        if g is None:
            g = self.guns[dev_id] = Gun(dev_id)
        return g

    def _event(self, g: Gun, what: tuple):
        self.events.append(("down", g.id, what, (g.x, g.y) if g.x is not None else None))
        del self.events[:-200]  # nobody reads them while a game runs

    # -- fed by the reader (or tests)

    def mouse(self, dev_id: str, down=(), up=(), pos=None, path=None):
        with self.lock:
            g = self.gun(dev_id)
            if path:
                g.paths.add(path)
            g.seen = time.monotonic()
            if pos is not None:
                g.x, g.y = pos
                g.absolute = True
            for b in down:
                if b not in g.buttons:
                    g.buttons.add(b)
                    self._event(g, ("mouse", b))
            for b in up:
                g.buttons.discard(b)

    def key(self, dev_id: str, vk: int, down: bool, path=None):
        with self.lock:
            g = self.gun(dev_id)
            if path:
                g.paths.add(path)
            g.seen = time.monotonic()
            if down and vk not in g.keys:
                g.keys.add(vk)
                self._event(g, ("key", vk))
            elif not down:
                g.keys.discard(vk)

    # -- read by the launcher

    def take_events(self) -> list:
        with self.lock:
            out, self.events = self.events, []
        return out

    def snapshot(self) -> list[Gun]:
        with self.lock:
            return [Gun(g.id, set(g.paths), g.x, g.y, set(g.buttons), set(g.keys), g.absolute, g.seen)
                    for g in self.guns.values()]

    def held(self, dev_id: str) -> set:
        """{("mouse", 0), ("key", 0x31), ...} that dev_id holds now ('*': any device)."""
        with self.lock:
            out = set()
            for g in self.guns.values():
                if dev_id in ("*", g.id):
                    out |= {("mouse", b) for b in g.buttons} | {("key", k) for k in g.keys}
            return out

    def is_down(self, b: dict) -> bool:
        if b.get("kind") == "mouse":
            return ("mouse", b["index"]) in self.held(b.get("device", "*"))
        if b.get("kind") == "key":
            return ("key", b["vk"]) in self.held(b.get("device", "*"))
        return False

    def combo_down(self, combo: list) -> bool:
        """One gun holds the whole combo. Right on one gun and middle on the other is two people playing."""
        with self.lock:
            devices = list(self.guns)
        for dev in devices:
            held = self.held(dev)
            if combo and all(b.get("device", "*") in ("*", dev) and
                             ((b["kind"], b.get("index", b.get("vk"))) in held) for b in combo):
                return True
        return False

    def clear(self):
        """Forget held buttons (after the launcher comes back: an 'up' may have been missed)."""
        with self.lock:
            for g in self.guns.values():
                g.buttons.clear()
                g.keys.clear()
            self.events.clear()


# ---------------------------------------------------------------------------
# Windows raw input

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    WM_INPUT = 0x00FF
    WM_INPUT_DEVICE_CHANGE = 0x00FE
    WM_CLOSE = 0x0010
    WM_QUIT = 0x0012
    RIDEV_INPUTSINK = 0x00000100
    RIDEV_DEVNOTIFY = 0x00002000
    RIDEV_REMOVE = 0x00000001
    RID_INPUT = 0x10000003
    RIDI_DEVICENAME = 0x20000007
    RIM_TYPEMOUSE, RIM_TYPEKEYBOARD = 0, 1
    MOUSE_MOVE_ABSOLUTE = 0x01
    MOUSE_VIRTUAL_DESKTOP = 0x02
    RI_KEY_BREAK = 0x01
    HWND_MESSAGE = wintypes.HWND(-3)
    # (down flag, up flag) for left, right, middle, 4, 5
    BUTTON_FLAGS = ((0x0001, 0x0002), (0x0004, 0x0008), (0x0010, 0x0020), (0x0040, 0x0080), (0x0100, 0x0200))

    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                    ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]

    class RAWINPUTDEVICE(ctypes.Structure):
        _fields_ = [("usUsagePage", wintypes.USHORT), ("usUsage", wintypes.USHORT),
                    ("dwFlags", wintypes.DWORD), ("hwndTarget", wintypes.HWND)]

    class RAWINPUTHEADER(ctypes.Structure):
        _fields_ = [("dwType", wintypes.DWORD), ("dwSize", wintypes.DWORD),
                    ("hDevice", wintypes.HANDLE), ("wParam", wintypes.WPARAM)]

    class _RAWMOUSE(ctypes.Structure):  # RAWMOUSE: 2 bytes of padding after usFlags, as the C union is 4-aligned
        _fields_ = [("usFlags", wintypes.USHORT), ("_pad", wintypes.USHORT),
                    ("usButtonFlags", wintypes.USHORT), ("usButtonData", wintypes.USHORT),
                    ("ulRawButtons", wintypes.ULONG), ("lLastX", wintypes.LONG), ("lLastY", wintypes.LONG),
                    ("ulExtraInformation", wintypes.ULONG)]

    class RAWKEYBOARD(ctypes.Structure):
        _fields_ = [("MakeCode", wintypes.USHORT), ("Flags", wintypes.USHORT), ("Reserved", wintypes.USHORT),
                    ("VKey", wintypes.USHORT), ("Message", wintypes.UINT), ("ExtraInformation", wintypes.ULONG)]

    class _DATA(ctypes.Union):
        _fields_ = [("mouse", _RAWMOUSE), ("keyboard", RAWKEYBOARD)]

    class RAWINPUT(ctypes.Structure):
        _fields_ = [("header", RAWINPUTHEADER), ("data", _DATA)]

    user32.DefWindowProcW.restype = LRESULT
    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                       wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
    user32.GetRawInputData.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPVOID,
                                       ctypes.POINTER(wintypes.UINT), wintypes.UINT]
    user32.GetRawInputData.restype = wintypes.UINT
    user32.GetRawInputDeviceInfoW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPVOID,
                                              ctypes.POINTER(wintypes.UINT)]
    user32.GetRawInputDeviceInfoW.restype = wintypes.UINT
    user32.RegisterRawInputDevices.argtypes = [ctypes.POINTER(RAWINPUTDEVICE), wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]


class RawInput:
    """Reads every mouse and keyboard on its own thread, into a GunState. Does nothing off Windows."""

    def __init__(self, state: GunState, log=lambda msg: None):
        self.state, self.log = state, log
        self.thread: threading.Thread | None = None
        self.hwnd = None
        self.names: dict = {}  # device handle -> path
        self.ok = False
        self.ready = threading.Event()

    def start(self) -> bool:
        if os.name != "nt":
            return False
        self.thread = threading.Thread(target=self._run, name="rawinput", daemon=True)
        self.thread.start()
        self.ready.wait(3)
        return self.ok

    def stop(self):
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)

    def _name(self, handle) -> str:
        key = handle or 0
        if key not in self.names:
            size = wintypes.UINT(0)
            user32.GetRawInputDeviceInfoW(handle, RIDI_DEVICENAME, None, ctypes.byref(size))
            buf = ctypes.create_unicode_buffer(size.value + 1)
            got = user32.GetRawInputDeviceInfoW(handle, RIDI_DEVICENAME, buf, ctypes.byref(size))
            self.names[key] = buf.value if got not in (0, 0xFFFFFFFF) else f"handle:{key}"
        return self.names[key]

    def _on_input(self, lparam):
        size = wintypes.UINT(0)
        user32.GetRawInputData(lparam, RID_INPUT, None, ctypes.byref(size), ctypes.sizeof(RAWINPUTHEADER))
        if not size.value:
            return
        buf = (ctypes.c_byte * max(size.value, ctypes.sizeof(RAWINPUT)))()
        if user32.GetRawInputData(lparam, RID_INPUT, buf, ctypes.byref(size),
                                  ctypes.sizeof(RAWINPUTHEADER)) in (0, 0xFFFFFFFF):
            return
        ri = ctypes.cast(buf, ctypes.POINTER(RAWINPUT)).contents
        if not ri.header.hDevice:  # injected input (SendInput) has no device
            return
        path = self._name(ri.header.hDevice)
        dev = device_id(path)
        if ri.header.dwType == RIM_TYPEMOUSE:
            m = ri.data.mouse
            down = [i for i, (d, _) in enumerate(BUTTON_FLAGS) if m.usButtonFlags & d]
            up = [i for i, (_, u) in enumerate(BUTTON_FLAGS) if m.usButtonFlags & u]
            pos = None
            if m.usFlags & MOUSE_MOVE_ABSOLUTE:  # 0..65535 across the main screen (or every screen: then roughly)
                pos = (max(0.0, min(1.0, m.lLastX / ABS_MAX)), max(0.0, min(1.0, m.lLastY / ABS_MAX)))
            self.state.mouse(dev, down, up, pos, path)
        elif ri.header.dwType == RIM_TYPEKEYBOARD:
            k = ri.data.keyboard
            if k.VKey and k.VKey != 0xFF:
                self.state.key(dev, k.VKey, not (k.Flags & RI_KEY_BREAK), path)

    def _run(self):
        try:
            def proc(hwnd, msg, wparam, lparam):
                if msg == WM_INPUT:
                    try:
                        self._on_input(lparam)
                    except Exception as e:  # never stop reading the guns over one odd report
                        self.log(f"raw input: {e!r}")
                elif msg == WM_CLOSE:
                    user32.DestroyWindow(hwnd)
                    user32.PostQuitMessage(0)
                    return 0
                return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

            self._proc = WNDPROC(proc)  # kept alive as long as the window
            hinst = kernel32.GetModuleHandleW(None)
            wc = WNDCLASSW(lpfnWndProc=self._proc, hInstance=hinst, lpszClassName="ArcadeGunsRawInput")
            user32.RegisterClassW(ctypes.byref(wc))
            self.hwnd = user32.CreateWindowExW(0, "ArcadeGunsRawInput", "ArcadeGuns raw input", 0, 0, 0, 0, 0,
                                               HWND_MESSAGE, None, hinst, None)
            devs = (RAWINPUTDEVICE * 2)(RAWINPUTDEVICE(0x01, 0x02, RIDEV_INPUTSINK, self.hwnd),
                                        RAWINPUTDEVICE(0x01, 0x06, RIDEV_INPUTSINK, self.hwnd))
            self.ok = bool(self.hwnd) and bool(user32.RegisterRawInputDevices(devs, 2, ctypes.sizeof(RAWINPUTDEVICE)))
            if not self.ok:
                self.log(f"raw input: couldn't register (error {ctypes.get_last_error()})")
        except Exception as e:
            self.log(f"raw input: {e!r}")
            self.ok = False
        finally:
            self.ready.set()
        if not self.ok:
            return
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))


# ---------------------------------------------------------------------------
# Keys a gun hasn't got

SCAN_CODES = {"1": 0x02, "2": 0x03, "3": 0x04, "4": 0x05, "5": 0x06, "6": 0x07, "Enter": 0x1C, "A": 0x1E}
GUN_BUTTONS = {"trigger": ("mouse", 0), "A": ("mouse", 1), "B": ("mouse", 2)}


def send_key(scan: int, down: bool):
    """Presses or lets go of a key, by its place on the keyboard, in whichever window has the focus."""
    if os.name != "nt":
        return

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class _U(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("size", ctypes.c_byte * (32 if ctypes.sizeof(ctypes.c_void_p) == 8 else 24))]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _U)]

    ev = INPUT(type=1)
    ev.u.ki = KEYBDINPUT(0, scan, 0x8 | (0 if down else 0x2), 0, 0)  # SCANCODE, KEYUP
    user32.SendInput(1, ctypes.byref(ev), ctypes.sizeof(INPUT))


class GunKeys:
    """For a game that takes its coins from the keyboard only: a gun's button presses the key for it.

    keys: {"B": "5"}, or {"B": ["1", "2"]} for a key per player. in_front() says whether the game has the focus; nothing is pressed when it hasn't, so no
    other program is ever typed into."""

    HOLD = 0.1  # long enough for a game that looks at its keys once a frame

    def __init__(self, keys: dict | None, in_front, send=send_key, players: list | None = None):
        self.keys = {GUN_BUTTONS[b]: [SCAN_CODES[x] for x in (k if isinstance(k, list) else [k]) if x in SCAN_CODES]
                     for b, k in (keys or {}).items() if b in GUN_BUTTONS}
        self.players = players or []  # device ids, player 1 first
        self.in_front, self.send = in_front, send
        self.down: dict[int, float] = {}  # scan code -> when to let go

    def update(self, events: list, now: float):
        for scan, until in list(self.down.items()):
            if now >= until:
                self.release(scan)
        for _, gun, what, _ in events:
            scans = self.keys.get(what)
            n = self.players.index(gun) if gun in self.players else 0
            scan = scans[min(n, len(scans) - 1)] if scans else None
            if scan and scan not in self.down and self.in_front():
                self.send(scan, True)
                self.down[scan] = now + self.HOLD

    def release(self, scan: int):
        self.down.pop(scan, None)
        self.send(scan, False)

    def end(self):
        for scan in list(self.down):
            self.release(scan)


# ---------------------------------------------------------------------------
# Which guns are plugged in, and who plays with which


def list_mice() -> list[str]:
    """The device path of every mouse (a gun is one), in the order Windows lists them, which is the order the
    emulators number them in. Remote desktop's own mouse is left out, as they do."""
    if os.name != "nt":
        return []

    class RAWINPUTDEVICELIST(ctypes.Structure):
        _fields_ = [("hDevice", wintypes.HANDLE), ("dwType", wintypes.DWORD)]

    size = ctypes.sizeof(RAWINPUTDEVICELIST)
    n = wintypes.UINT(0)
    user32.GetRawInputDeviceList(None, ctypes.byref(n), size)
    if not n.value:
        return []
    devs = (RAWINPUTDEVICELIST * n.value)()
    got = user32.GetRawInputDeviceList(devs, ctypes.byref(n), size)
    if got in (0, -1, 0xFFFFFFFF):
        return []
    out = []
    for d in devs[:got]:
        if d.dwType != RIM_TYPEMOUSE:
            continue
        ln = wintypes.UINT(0)
        user32.GetRawInputDeviceInfoW(d.hDevice, RIDI_DEVICENAME, None, ctypes.byref(ln))
        buf = ctypes.create_unicode_buffer(ln.value + 1)
        if user32.GetRawInputDeviceInfoW(d.hDevice, RIDI_DEVICENAME, buf, ctypes.byref(ln)) in (0, 0xFFFFFFFF):
            continue
        if "root#rdp_" not in buf.value.lower():
            out.append(buf.value)
    return out


def product_name(path: str) -> str:
    """The name a mouse gives itself over USB, or ""."""
    if os.name != "nt":
        return ""
    k32 = ctypes.WinDLL("kernel32")
    k32.CreateFileW.restype = ctypes.c_void_p
    h = k32.CreateFileW(path, 0, 3, None, 3, 0, None)  # only to ask: neither read nor write
    if h in (None, ctypes.c_void_p(-1).value):
        return ""
    buf = ctypes.create_unicode_buffer(128)
    try:
        return buf.value if ctypes.WinDLL("hid").HidD_GetProductString(ctypes.c_void_p(h), buf, 256) else ""
    finally:
        k32.CloseHandle(ctypes.c_void_p(h))


def mouse_names(paths: list[str], product=product_name) -> dict[str, str]:
    """{device path: name} the way hotd3-recomp names them: the USB product name, "#2" for a second of the same."""
    out, seen = {}, {}
    for p in sorted(p for p in paths if "RDP_MOU" not in p.upper() and "ROOT#" not in p.upper()):
        m = re.search(r"VID_[0-9A-F]{4}&PID_[0-9A-F]{4}", p.upper())
        name = product(p) or (f"Mouse ({m.group(0)})" if m else "Mouse")
        name = name.rstrip(" ")
        seen[name] = seen.get(name, 0) + 1
        out[p] = name if seen[name] == 1 else f"{name} #{seen[name]}"
    return out


def choose_players(saved: list, paths: list[str]) -> list[str]:
    """The device ids that play, player 1 first (at most two): the guns you set up, if they are plugged in, else
    the GUN4IR guns in the order of the player number in their firmware. One gun alone is always player 1."""
    here = []
    for p in paths:
        if device_id(p) not in here:
            here.append(device_id(p))
    chosen = [d for d in saved if d in here]
    if not chosen:
        chosen = sorted((d for d in here if gun4ir_player(*parse_ids(d))), key=lambda d: gun4ir_player(*parse_ids(d)))
    return chosen[:2]


# ---------------------------------------------------------------------------
# GUN4IR serial ports


def gun4ir_ports() -> dict[int, str]:
    """{player: "COM5"} for every GUN4IR gun plugged in now: its serial interface (MI_00) is the board's USB id,
    and Windows keeps each one's port name under Enum\\USB. Only ports that exist now count."""
    if os.name != "nt":
        return {}
    import winreg
    present = set()
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as k:
            i = 0
            while True:
                try:
                    present.add(str(winreg.EnumValue(k, i)[1]).upper())
                except OSError:
                    break
                i += 1
    except OSError:
        return {}
    out = {}
    for pid, player in GUN4IR_PLAYERS.items():
        base = rf"SYSTEM\CurrentControlSet\Enum\USB\VID_{GUN4IR_VID:04X}&PID_{pid:04X}&MI_00"
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as k:
                i = 0
                while True:
                    try:
                        inst = winreg.EnumKey(k, i)
                    except OSError:
                        break
                    i += 1
                    try:
                        with winreg.OpenKey(k, inst + r"\Device Parameters") as p:
                            port = str(winreg.QueryValueEx(p, "PortName")[0]).upper()
                    except OSError:
                        continue
                    if port in present and player not in out:
                        out[player] = port
        except OSError:
            continue
    return out
