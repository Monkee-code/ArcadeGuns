"""Tells each emulator which gun is player 1 and which is player 2, just before a game starts.

Every emulator numbers the guns its own way, and Windows may list them in another order after a replug, so this is
written again at every start from the guns that are plugged in. With no gun set up, the desk mouse plays as player 1.
Only the emulators inside the launcher's own folder are touched, and only the settings named here.
"""
from __future__ import annotations

import re
from pathlib import Path
from xml.sax.saxutils import quoteattr

from guns import device_id


def set_ini(path: Path, section: str, values: dict, quote: bool = False):
    """Set keys in one section of an ini file, keeping everything else in it as it is."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        text = ""
    lines = text.splitlines()
    todo = dict(values)
    out, inside, at = [], False, None
    for line in lines:
        head = re.match(r"\s*\[\s*(.*?)\s*\]", line)
        if head:
            if inside:
                at = len(out)
            inside = head.group(1).lower() == section.lower()
            if inside:
                at = None
        elif inside:
            m = re.match(r"\s*([^=;#]+?)\s*=", line)
            if m and m.group(1) in values:
                if m.group(1) not in todo:
                    continue  # the same key twice
                line = _ini_line(m.group(1), todo.pop(m.group(1)), quote)
        out.append(line)
        if inside:
            at = len(out)
    if todo:
        new = [_ini_line(k, v, quote) for k, v in todo.items()]
        if not any(re.match(r"\s*\[\s*" + re.escape(section) + r"\s*\]", ln, re.I) for ln in out):
            out += [f"[{section}]"] if not out or not out[-1].strip() else ["", f"[{section}]"]
            at = len(out)
        out[at:at] = new
    new_text = "\n".join(out) + "\n"
    if new_text != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(new_text, encoding="utf-8")


def _ini_line(k, v, quote):
    v = str(v)
    return f'{k} = "{v}"' if quote and not re.fullmatch(r"-?\d+|true|false", v) else f"{k} = {v}"


def paths_of(players: list, mice: list) -> list:
    """Each player's mouse device path."""
    return [next((p for p in mice if device_id(p) == d), None) for d in players]


# -- MAME: numbered by part of the device's path (ctrlr/ArcadeGuns.cfg)

def mame(exe_dir: Path, players: list, mice: list, opts: dict) -> list:
    """A GUNCODE per player. Middle click (the B button) is coin and start, so a gun alone can play; the pedal is
    the A button (right click), as the guns send it."""
    rows = []
    for i, path in enumerate(p for p in paths_of(players, mice) if p):
        part = path.split("{")[0].removeprefix("\\\\?\\").rstrip("#")
        if m := re.search(r"VID_2341&PID_80\w\w", path, re.I):
            part = m.group(0)
        rows.append(f"            <mapdevice device={quoteattr(part)} controller=\"GUNCODE_{i + 1}\" />")
    kind = "GUNCODE" if rows else "MOUSECODE"
    ports = []
    for n, coin, start in ((1, "KEYCODE_5", "KEYCODE_1"), (2, "KEYCODE_6", "KEYCODE_2")):
        b = f"{kind}_{n}_BUTTON"
        ports += [f'            <port type="COIN{n}"><newseq type="standard">{coin} OR {b}3</newseq></port>',
                  f'            <port type="START{n}"><newseq type="standard">{start} OR {b}3</newseq></port>',
                  f'            <port type="P{n}_PEDAL"><newseq type="increment">{b}2</newseq></port>']
    text = ('<?xml version="1.0"?>\n<!-- written by ArcadeGuns before each game -->\n<mameconfig version="10">\n'
            '    <system name="default">\n        <input>\n' + "\n".join(rows + ports) +
            "\n        </input>\n    </system>\n</mameconfig>\n")
    (exe_dir / "ctrlr").mkdir(exist_ok=True)
    (exe_dir / "ctrlr" / "ArcadeGuns.cfg").write_text(text, encoding="utf-8")
    args = ["-ctrlr", "ArcadeGuns"]
    if rows:
        return args + ["-lightgun", "-lightgunprovider", "rawinput", "-lightgun_device", "lightgun"]
    return args + ["-mouse", "-lightgun_device", "mouse"]


# -- Supermodel: MOUSE1, MOUSE2... in the reverse of Windows' order

def supermodel(exe_dir: Path, players: list, mice: list, opts: dict) -> list:
    ini = exe_dir / "Config" / "Supermodel.ini"
    order = list(reversed(mice))
    paths = [p for p in paths_of(players, mice) if p]
    names = [f"MOUSE{order.index(p) + 1}" for p in paths] or ["MOUSE"]
    v = {}
    for i in range(2):
        s = "" if i == 0 else "2"
        m = names[i] if i < len(names) else None
        keys = ("KEY_A", "KEY_S", "KEY_1", "KEY_3") if i == 0 else ("NONE", "NONE", "KEY_2", "KEY_4")

        def bind(key, part):
            return ",".join(x for x in (key if key != "NONE" or not m else None, f"{m}_{part}" if m else None) if x)

        for kind in ("Gun", "AnalogGun"):
            v[f"Input{kind}X{s}"] = f"{m}_XAXIS" if m else "NONE"
            v[f"Input{kind}Y{s}"] = f"{m}_YAXIS" if m else "NONE"
        v[f"InputTrigger{s}"] = v[f"InputAnalogTriggerLeft{s}"] = bind(keys[0], "LEFT_BUTTON")
        v[f"InputOffscreen{s}"] = v[f"InputAnalogTriggerRight{s}"] = bind(keys[1], "RIGHT_BUTTON")
        v[f"InputAutoTrigger{s}"] = 1
        v[f"InputStart{i + 1}"] = bind(keys[2], "MIDDLE_BUTTON")
        v[f"InputCoin{i + 1}"] = bind(keys[3], "MIDDLE_BUTTON")
    v["InputSystem"] = "rawinput" if paths else "dinput"
    set_ini(ini, "Global", v, quote=True)
    return []


# -- Flycast: each mouse has its own "maple port" entry in emu.cfg, by device path

def flycast(exe_dir: Path, players: list, mice: list, opts: dict) -> list:
    paths = [p for p in paths_of(players, mice) if p]
    v = {"RawInput": "yes" if paths else "no", "device1": 7, "device2": 7 if len(paths) > 1 else 10}
    for p in mice if paths else []:
        uid = "raw_mouse_" + re.sub(r"[=\[\]]", "_", p.removeprefix("\\\\?\\HID#"))
        v["maple_" + uid] = paths.index(p) if p in paths else 3  # the desk mouse out of the way, on port 4
    set_ini(exe_dir / "emu.cfg", "input", v)
    set_ini(exe_dir / "emu.cfg", "window", {"fullscreen": "yes"})
    return []


# -- RetroArch: "raw" input driver, a mouse number per player, in a file added to its own settings

def retroarch(exe_dir: Path, players: list, mice: list, opts: dict) -> list:
    """opts: {"core": "nestopia", "devices": {"2": 262}, "gun_ports": [2], "core_options": {...}}. Trigger = left click, off-screen
    shot = right click, start = middle click."""
    order = list(reversed(mice))  # as its log numbers them
    paths = [p for p in paths_of(players, mice) if p]
    v = {"input_driver": "raw" if paths else "dinput", "video_fullscreen": "true", "config_save_on_exit": "false",
         "pause_nonactive": "false", "confirm_quit": "false", "input_auto_mouse_grab": "false",
         "core_options_path": ":\\ArcadeGuns-core-options.cfg", "global_core_options": "true"}
    ports = opts.get("gun_ports", [1, 2])
    for i, port in enumerate(ports):
        if i < len(paths):
            v[f"input_player{port}_mouse_index"] = order.index(paths[i])
        for name, button in (("trigger", 1), ("offscreen_shot", 2), ("start", 3), ("aux_a", 2)):
            v[f"input_player{port}_gun_{name}_mbtn"] = button
    # the console's own pad, for games that start (or choose) with it: start = middle click, select = right click
    if paths:
        v["input_player1_mouse_index"] = order.index(paths[0])
    v |= {"input_player1_start_mbtn": 3, "input_player1_select_mbtn": 2}
    write_flat(exe_dir / "ArcadeGuns.cfg", v)
    write_flat(exe_dir / "ArcadeGuns-core-options.cfg", opts.get("core_options", {}))
    out = ["--appendconfig", str(exe_dir / "ArcadeGuns.cfg"), "-L", str(exe_dir / "cores" / f"{opts['core']}_libretro.dll")]
    for port, device in (opts.get("devices") or {}).items():
        out += ["-d", f"{port}:{device}"]
    return out


# -- DuckStation: Pointer-0, Pointer-1... are the mice sorted by device path

def duckstation(exe_dir: Path, players: list, mice: list, opts: dict) -> list:
    """opts: {"gun": "GunCon" or "Justifier"}. The pedal (right click) is the gun's A, middle click its B or Start."""
    ini = exe_dir / "settings.ini"
    order = sorted(mice)
    paths = [p for p in paths_of(players, mice) if p]
    set_ini(ini, "Main", {"SetupWizardIncomplete": "false", "ConfirmPowerOff": "false", "SaveStateOnExit": "false"})
    set_ini(ini, "AutoUpdater", {"CheckAtStartup": "false"})
    set_ini(ini, "InputSources", {"RawInput": "true" if paths else "false"})
    kind = opts.get("gun", "GunCon")
    for i in range(2):
        if i and len(paths) < 2:
            set_ini(ini, "Pad2", {"Type": "None"})
            continue
        ptr = f"Pointer-{order.index(paths[i]) if i < len(paths) else 0}"
        v = {"Type": kind, "Pointer": ptr, "Trigger": f"{ptr}/LeftButton"}
        if kind == "GunCon":
            v |= {"A": f"{ptr}/RightButton", "B": f"{ptr}/MiddleButton"}
        else:
            v |= {"Start": f"{ptr}/MiddleButton", "Back": f"{ptr}/RightButton"}
        set_ini(ini, f"Pad{i + 1}", v)
    return []


# -- PCSX2: one pointer only (the Windows cursor), so one gun

def pcsx2(exe_dir: Path, players: list, mice: list, opts: dict) -> list:
    ini = exe_dir / "inis" / "PCSX2.ini"
    set_ini(ini, "UI", {"SettingsVersion": 1, "SetupWizardIncomplete": "false", "ConfirmShutdown": "false",
                        "StartFullscreen": "true", "HideMouseCursor": "true"})
    set_ini(ini, "AutoUpdater", {"CheckAtStartup": "false"})
    v = {"Type": "guncon2"}
    for name, button in (("Trigger", "LeftButton"), ("A", "RightButton"), ("Start", "MiddleButton")):
        v[f"guncon2_{name}"] = f"Pointer-0/{button}"
    usb = opts.get("usb", 1)
    set_ini(ini, f"USB{usb}", v)
    set_ini(ini, f"USB{3 - usb}", {"Type": "None"})
    return []


# -- Dolphin: the Windows cursor is the Wii Remote's pointer, so one gun

def dolphin(exe_dir: Path, players: list, mice: list, opts: dict) -> list:
    user = exe_dir / "User" / "Config"
    set_ini(user / "Dolphin.ini", "Interface", {"ConfirmStop": "False", "CursorVisibility": 0})
    set_ini(user / "Dolphin.ini", "Display", {"Fullscreen": "True"})
    set_ini(user / "Dolphin.ini", "Analytics", {"PermissionAsked": "True", "Enabled": "False"})
    set_ini(user / "WiimoteNew.ini", "Wiimote1", {
        "Source": 1, "Device": "DInput/0/Keyboard Mouse", "Buttons/B": "`Click 0`", "Buttons/A": "`Click 1`",
        "Buttons/+": "`Click 2`", "IR/Up": "`Cursor Y-`", "IR/Down": "`Cursor Y+`", "IR/Left": "`Cursor X-`",
        "IR/Right": "`Cursor X+`", "Extension": opts.get("extension", "None")})
    return []


def write_flat(path: Path, values: dict):
    path.write_text("".join(f'{k} = "{v}"\n' for k, v in values.items()), encoding="utf-8")


SETUPS = {"mame": mame, "supermodel": supermodel, "flycast": flycast, "retroarch": retroarch,
          "duckstation": duckstation, "pcsx2": pcsx2, "dolphin": dolphin}


def prepare(kind: str | None, exe_dir: Path, players: list, mice: list, opts: dict | None = None) -> list:
    """Writes that emulator's settings; returns what to add to its command line."""
    fn = SETUPS.get(kind or "")
    return fn(exe_dir, players, mice, opts or {}) if fn else []
