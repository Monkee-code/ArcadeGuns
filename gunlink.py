"""Talks to GUN4IR guns over their serial port, and listens to what the running game says the gun should do.

While a game runs, the launcher can
  - put each gun in the mode that game needs (its "gun" entry in launcher.json), and back when it ends
  - fire the recoil and the rumble when the game says so, instead of on every trigger pull

Two ways of hearing the game, both invented for MAME Hooker and spoken by other programs too:
  windows   window messages (MAME -output windows, Supermodel -outputs=win): no port to open, no firewall question
  network   lines of "name = value" on TCP port 8000 (the namco22 ports, some recompilations)

GUN4IR commands used (its user guide): S0/S1 = the solenoid/the rumble only moves when told to, E = back to normal,
F0.2.n/F1.2.n = n pulses (0: one, if it is idle), M<mode>.<option> = a mode, not saved in the gun.
"""
from __future__ import annotations

import os
import queue
import re
import socket
import threading
import time

BAUD = 9600  # the gun is a USB serial device and takes any speed, but 1200 would restart it in its bootloader
PORT = 8000

# launcher.json's "gun" entry -> GUN4IR mode commands
MODES = {
    "input": (0, {"mouse": 0, "gamepad": 1, "hybrid": 2}),
    "offscreen": (1, {"off": 0, "corner": 1, "button": 2, "normal": 3}),
    "pedal": (2, {"separate": 0, "reload": 1}),
    "aspect": (3, {"full": 0, "4:3": 1}),
}
NORMAL = {"input": "mouse", "offscreen": "corner", "pedal": "reload", "aspect": "full"}  # the firmware's defaults


def mode_commands(wanted: dict | None) -> list[str]:
    out = []
    for name, option in (wanted or {}).items():
        mode, options = MODES.get(name, (None, {}))
        if option in options:
            out.append(f"M{mode}.{options[option]}")
    return out


def restore_commands(wanted: dict | None, normal: dict | None = None) -> list[str]:
    """Only what the game changed goes back, to the settings' "gun_normal" or the firmware's defaults."""
    back = {**NORMAL, **(normal or {})}
    return mode_commands({k: back[k] for k in (wanted or {}) if k in back})


def recoil_player(name: str, signals: dict | None = None) -> int | None:
    """Which player's gun an output belongs to: launcher.json's "signals", else what its name says. None: not recoil."""
    if signals:
        return signals.get(name)
    low = name.lower()
    if "recoil" not in low:
        return None
    if m := re.search(r"(?:player|p)_?(\d)", low):
        return int(m.group(1))
    if "left" in low or "right" in low:
        return 1 if "left" in low else 2
    if m := re.search(r"recoil_?(\d)$", low):
        return int(m.group(1)) + 1  # recoil0 is player 1
    return 1


# ---------------------------------------------------------------------------
# Serial

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    INVALID = ctypes.c_void_p(-1).value

    class DCB(ctypes.Structure):
        _fields_ = [("DCBlength", wintypes.DWORD), ("BaudRate", wintypes.DWORD), ("fBits", wintypes.DWORD),
                    ("wReserved", wintypes.WORD), ("XonLim", wintypes.WORD), ("XoffLim", wintypes.WORD),
                    ("ByteSize", ctypes.c_byte), ("Parity", ctypes.c_byte), ("StopBits", ctypes.c_byte),
                    ("XonChar", ctypes.c_char), ("XoffChar", ctypes.c_char), ("ErrorChar", ctypes.c_char),
                    ("EofChar", ctypes.c_char), ("EvtChar", ctypes.c_char), ("wReserved1", wintypes.WORD)]

    class COMMTIMEOUTS(ctypes.Structure):
        _fields_ = [(n, wintypes.DWORD) for n in ("ri", "rm", "rc", "wm", "wc")]

    _k32.CreateFileW.restype = ctypes.c_void_p
    _k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                 wintypes.DWORD, ctypes.c_void_p]
    _k32.WriteFile.argtypes = [ctypes.c_void_p, ctypes.c_char_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                               ctypes.c_void_p]
    for _f in ("GetCommState", "SetCommState", "SetCommTimeouts", "CloseHandle"):
        getattr(_k32, _f).argtypes = [ctypes.c_void_p] + ([ctypes.c_void_p] if _f != "CloseHandle" else [])


class ComPort:
    """One open serial port, write only."""

    def __init__(self, name: str):
        self.h = _k32.CreateFileW("\\\\.\\" + name, 0xC0000000, 0, None, 3, 0, None)
        if self.h in (None, INVALID):
            raise OSError(f"can't open {name} (error {ctypes.get_last_error()}; another program may be using it)")
        dcb = DCB(DCBlength=ctypes.sizeof(DCB))
        _k32.GetCommState(self.h, ctypes.byref(dcb))
        dcb.BaudRate, dcb.ByteSize, dcb.Parity, dcb.StopBits = BAUD, 8, 0, 0
        dcb.fBits = 0x1 | (1 << 4) | (1 << 12)  # binary, DTR on, RTS on, no flow control
        _k32.SetCommState(self.h, ctypes.byref(dcb))
        _k32.SetCommTimeouts(self.h, ctypes.byref(COMMTIMEOUTS(0xFFFFFFFF, 0, 0, 0, 250)))

    def write(self, data: bytes):
        n = wintypes.DWORD(0)
        if not _k32.WriteFile(self.h, data, len(data), ctypes.byref(n), None) or n.value != len(data):
            raise OSError(f"serial write failed (error {ctypes.get_last_error()})")

    def close(self):
        if self.h:
            _k32.CloseHandle(self.h)
            self.h = None


class SerialGun:
    """Sends commands to one gun on its own thread, so a slow or unplugged gun never holds up the launcher."""

    def __init__(self, port: str, log=lambda msg: None, opener=ComPort):
        self.port, self.log, self.opener = port, log, opener
        self.q: queue.Queue = queue.Queue(maxsize=64)
        self.thread = threading.Thread(target=self._run, name=f"gun {port}", daemon=True)
        self.thread.start()

    def send(self, *commands: str):
        for c in commands:
            try:
                self.q.put_nowait(c)
            except queue.Full:
                pass  # recoil that can't keep up is dropped, not saved for later

    def close(self, timeout: float = 1.5):
        try:
            self.q.put(None, timeout=timeout)
        except queue.Full:
            return
        self.thread.join(timeout)

    def _run(self):
        try:
            com = self.opener(self.port)
        except OSError as e:
            self.log(f"gun on {self.port}: {e}")
            while self.q.get() is not None:
                pass
            return
        try:
            while (c := self.q.get()) is not None:
                com.write(c.encode("ascii"))
                time.sleep(0.004)
        except OSError as e:
            self.log(f"gun on {self.port}: {e}")
            while self.q.get() is not None:
                pass
        finally:
            com.close()


# ---------------------------------------------------------------------------
# What the game says


class NetworkOutputs:
    """Lines of "name = value" from the game's TCP port, until stop()."""

    def __init__(self, on_signal, port: int = PORT, log=lambda msg: None):
        self.on_signal, self.port, self.log = on_signal, port, log
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self._run, name="network outputs", daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.stopping.set()
        self.thread.join(1.5)

    def _run(self):
        while not self.stopping.is_set():
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.5) as s:
                    s.settimeout(0.3)
                    self.log(f"outputs: connected to the game on port {self.port}")
                    self._read(s)
            except OSError:
                pass
            self.stopping.wait(0.5)

    def _read(self, s):
        buf = b""
        while not self.stopping.is_set():
            try:
                data = s.recv(4096)
            except socket.timeout:
                continue
            if not data:
                return
            *lines, buf = re.split(rb"[\r\n\0]+", buf + data)
            for line in lines:
                name, sep, value = line.decode("ascii", "replace").partition("=")
                if sep:
                    self.on_signal(name.strip(), parse_value(value))


def parse_value(v: str) -> int:
    v = v.strip()
    try:
        return int(v)
    except ValueError:
        try:
            return int(v, 16)
        except ValueError:
            return 0


class WindowOutputs:
    """MAME's window-message outputs: registers with the program's "MAMEOutput" window and is sent every change."""

    def __init__(self, on_signal, log=lambda msg: None):
        self.on_signal, self.log = on_signal, log
        self.names: dict[int, str] = {}
        self.game_hwnd = None
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self._run, name="window outputs", daemon=True)

    def start(self):
        if os.name == "nt":
            self.thread.start()
        return self

    def stop(self):
        self.stopping.set()
        if self.thread.is_alive():
            self.thread.join(1.5)

    def _run(self):
        import guns as g  # its window plumbing: WNDPROC, WNDCLASSW, the user32 signatures
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.FindWindowW.restype = wintypes.HWND
        u.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        u.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                          wintypes.UINT, wintypes.UINT, ctypes.c_void_p]
        u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT,
                                   wintypes.UINT]
        u.IsWindow.argtypes = [wintypes.HWND]
        msg_id = {n: u.RegisterWindowMessageW(f"MAMEOutput{n}")
                  for n in ("UpdateState", "Register", "Unregister", "GetIDString")}

        class COPYDATASTRUCT(ctypes.Structure):
            _fields_ = [("dwData", ctypes.c_size_t), ("cbData", wintypes.DWORD), ("lpData", ctypes.c_void_p)]

        client = 0x47554E  # any number of our own
        hwnd = None

        def proc(h, msg, wparam, lparam):
            try:
                if msg == 0x004A:  # WM_COPYDATA: an output's name
                    cds = ctypes.cast(lparam, ctypes.POINTER(COPYDATASTRUCT)).contents
                    if cds.dwData == 1 and cds.cbData > 4:
                        raw = ctypes.string_at(cds.lpData, cds.cbData)
                        self.names[int.from_bytes(raw[:4], "little")] = raw[4:].split(b"\0")[0].decode("ascii", "replace")
                    return 1
                if msg == msg_id["UpdateState"]:
                    n = int(wparam)
                    if n not in self.names and self.game_hwnd:
                        u.SendMessageTimeoutW(self.game_hwnd, msg_id["GetIDString"], hwnd, n, 2, 500, None)
                    if n in self.names:
                        self.on_signal(self.names[n], int(lparam))
                    return 1
            except Exception as e:
                self.log(f"outputs: {e!r}")
            return g.user32.DefWindowProcW(h, msg, wparam, lparam)

        keep = g.WNDPROC(proc)
        hinst = g.kernel32.GetModuleHandleW(None)
        name = f"ArcadeGunsOutputs{id(self)}"
        wc = g.WNDCLASSW(lpfnWndProc=keep, hInstance=hinst, lpszClassName=name)
        g.user32.RegisterClassW(ctypes.byref(wc))
        hwnd = g.user32.CreateWindowExW(0, name, name, 0, 0, 0, 0, 0, g.HWND_MESSAGE, None, hinst, None)
        m, look = wintypes.MSG(), 0.0
        while hwnd and not self.stopping.is_set():
            while u.PeekMessageW(ctypes.byref(m), None, 0, 0, 1):
                g.user32.DispatchMessageW(ctypes.byref(m))
            if time.monotonic() > look:
                look = time.monotonic() + 0.5
                if not (self.game_hwnd and u.IsWindow(self.game_hwnd)):
                    self.names.clear()
                    self.game_hwnd = u.FindWindowW("MAMEOutput", "MAMEOutput")
                    if self.game_hwnd:
                        self.log("outputs: connected to the game's output window")
                        u.PostMessageW(self.game_hwnd, msg_id["Register"], hwnd, client)
            time.sleep(0.002)
        if self.game_hwnd:
            u.PostMessageW(self.game_hwnd, msg_id["Unregister"], hwnd or 0, client)
        if hwnd:
            g.user32.DestroyWindow(hwnd)
        u.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
        u.UnregisterClassW(name, hinst)


# ---------------------------------------------------------------------------
# A game's session


class GunSession:
    """From a game's start to its end: the guns' modes, then recoil and rumble from its signals.

    links: {player: SerialGun}. recoil: "game" (its signals when it has them), "trigger" (always the gun's own,
    on each shot) or "off". With "game" the gun keeps its own recoil until the game has asked for it twice (some
    games switch the line once while they start), and only then is left to the game: no signal, no silent gun."""

    TAKE_AFTER = 2

    REPEAT = 0.07  # a signal held on (automatic fire) asks for another pulse this often; the gun fires when it's idle

    def __init__(self, links: dict, gun: dict | None, feedback: dict | None, recoil: str = "game", rumble: bool = True,
                 normal: dict | None = None, log=lambda msg: None, listeners: bool = True):
        self.links, self.gun, self.normal, self.log = links, gun, normal, log
        self.feedback = feedback if recoil == "game" else None
        self.rumble = rumble
        self.seen: set = set()
        self.asked = 0  # how often the game asked for recoil
        self.on: dict[int, float] = {}  # player -> when the last pulse was asked for
        self.lock = threading.Lock()
        self.listener = None
        off = [c for c, wanted in (("S0", recoil == "off"), ("S1", not rumble)) if wanted]
        self.taken = bool(off)
        for link in links.values():
            link.send(*mode_commands(gun), *off)
        if self.feedback and listeners:
            kind = self.feedback.get("kind", "windows")
            self.listener = (NetworkOutputs(self.signal, self.feedback.get("port", PORT), log) if kind == "network"
                             else WindowOutputs(self.signal, log)).start()

    def signal(self, name: str, value: int):
        if not self.feedback:  # the Menu says the gun decides, or nothing does
            return
        if name not in self.seen and len(self.seen) < 60:
            self.seen.add(name)
        player = recoil_player(name, (self.feedback or {}).get("signals"))
        if player is None:
            return
        with self.lock:
            if value:
                if player not in self.on:
                    self.asked += 1
                    if self.asked == self.TAKE_AFTER:
                        self.take()
                    self.pulse(player)
                    self.on[player] = time.monotonic()
            else:
                self.on.pop(player, None)

    def take(self):
        """From now on the solenoid (and the rumble) of every gun moves only when the game says so."""
        self.taken = True
        for link in self.links.values():
            link.send("S0", *(["S1"] if self.rumble else []))

    def pulse(self, player: int):
        link = self.links.get(player) if self.asked >= self.TAKE_AFTER else None
        if link:
            link.send("F0.2.0", *(["F1.2.0"] if self.rumble else []))

    def update(self):
        """Called often by the launcher: keeps automatic fire going while a signal stays on."""
        now = time.monotonic()
        with self.lock:
            for player, last in list(self.on.items()):
                if now - last >= self.REPEAT:
                    self.pulse(player)
                    self.on[player] = now

    def end(self):
        if self.listener:
            self.listener.stop()
        if self.seen:
            self.log("outputs: the game sent " + ", ".join(sorted(self.seen)))
        for link in self.links.values():
            link.send(*(["E"] if self.taken else []), *restore_commands(self.gun, self.normal))
