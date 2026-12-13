"""Tells each emulator which gun is player 1 and which is player 2, just before a game starts.

Every emulator numbers the guns its own way, and Windows may list them in another order after a replug, so this is
written again at every start from the guns that are plugged in. With no gun set up, the desk mouse plays as player 1.
Only the emulators inside the launcher's own folder are touched, and only the settings named here.
"""
from __future__ import annotations

import json
import re
import struct
from pathlib import Path
from xml.sax.saxutils import quoteattr

import guns
from guns import device_id


def set_ini(path: Path, section: str, values: dict, quote: bool = False):
    """Set keys in one section of an ini file, keeping everything else in it as it is. A list is the key once per
    item, as DuckStation and PCSX2 write a button with two bindings."""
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
                out += _ini_lines(m.group(1), todo.pop(m.group(1)), quote)
                at = len(out)
                continue
        out.append(line)
        if inside and (line.strip() or at is None):
            at = len(out)
    if todo:
        new = [ln for k, v in todo.items() for ln in _ini_lines(k, v, quote)]
        if not any(re.match(r"\s*\[\s*" + re.escape(section) + r"\s*\]", ln, re.I) for ln in out):
            out += [f"[{section}]"] if not out or not out[-1].strip() else ["", f"[{section}]"]
            at = len(out)
        out[at:at] = new
    new_text = "\n".join(out) + "\n"
    if new_text != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(new_text, encoding="utf-8")


def _ini_lines(k, v, quote):
    return [_ini_line(k, x, quote) for x in (v if isinstance(v, list) else [v])]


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
        ports += [f'            <port type="COIN{n}"><newseq type="standard">{coin} OR {b}3 OR JOYCODE_{n}_SELECT</newseq></port>',
                  f'            <port type="START{n}"><newseq type="standard">{start} OR {b}3 OR JOYCODE_{n}_START</newseq></port>',
                  f'            <port type="P{n}_PEDAL"><newseq type="increment">{b}2</newseq></port>']
    text = ('<?xml version="1.0"?>\n<!-- written by ArcadeGuns before each game -->\n<mameconfig version="10">\n'
            '    <system name="default">\n        <input>\n' + "\n".join(rows + ports) +
            "\n        </input>\n    </system>\n</mameconfig>\n")
    (exe_dir / "ctrlr").mkdir(exist_ok=True)
    (exe_dir / "ctrlr" / "ArcadeGuns.cfg").write_text(text, encoding="utf-8")
    ui = exe_dir / "ui.ini"  # no "known problems, press any key" box: a gun has no keys
    if not ui.exists():
        ui.write_text("skip_warnings             1\n", encoding="utf-8")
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
        v[f"InputStart{i + 1}"] = bind(keys[2], "MIDDLE_BUTTON") + f",JOY{i + 1}_BUTTON8"  # a pad's Start and Back
        v[f"InputCoin{i + 1}"] = bind(keys[3], "MIDDLE_BUTTON") + f",JOY{i + 1}_BUTTON7"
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
    set_ini(exe_dir / "emu.cfg", "config", {"pvr.rend": 2})  # Direct3D 11, the CRT filter's way in
    set_ini(exe_dir / "emu.cfg", "window", {"fullscreen": "yes"})
    return []


# -- RetroArch: "raw" input driver, a mouse number per player, in a file added to its own settings

def retroarch(exe_dir: Path, players: list, mice: list, opts: dict) -> list:
    """opts: {"core": "nestopia", "devices": {"2": 262}, "gun_ports": [2], "core_options": {...}}. Trigger = left click, off-screen
    shot = right click, start = middle click."""
    order = list(reversed(mice))  # as its log numbers them
    paths = [p for p in paths_of(players, mice) if p]
    v = {"input_driver": "raw" if paths else "dinput", "input_joypad_driver": "xinput", "input_player1_joypad_index": 0, "video_fullscreen": "true", "config_save_on_exit": "false",
         "pause_nonactive": "false", "confirm_quit": "false", "input_auto_mouse_grab": "false",
         "core_options_path": ":\\ArcadeGuns-core-options.cfg", "global_core_options": "true"}
    ports = opts.get("gun_ports", [1, 2])
    for i, port in enumerate(ports):
        if i < len(paths):
            v[f"input_player{port}_mouse_index"] = order.index(paths[i])
        for name, button in (("trigger", 1), ("offscreen_shot", 2), ("start", 3), ("aux_a", 2)):
            v[f"input_player{port}_gun_{name}_mbtn"] = button
        if i == 0:  # the controller beside the guns, for what a gun hasn't got
            v[f"input_player{port}_joypad_index"] = 0
            for name, button in (("start", 6), ("select", 7), ("dpad_up", "h0up"), ("dpad_down", "h0down"),
                                 ("dpad_left", "h0left"), ("dpad_right", "h0right")):
                v[f"input_player{port}_gun_{name}_btn"] = button
    # the console's own pad, for games that start (or choose) with it: start = middle click, select = right click
    if paths:
        v["input_player1_mouse_index"] = order.index(paths[0])
    v |= {"input_player1_start_mbtn": 3, "input_player1_select_mbtn": 2}
    write_flat(exe_dir / "ArcadeGuns.cfg", v)
    write_flat(exe_dir / "ArcadeGuns-core-options.cfg", opts.get("core_options", {}))
    out = ["--appendconfig", str(exe_dir / "ArcadeGuns.cfg"), "-L", str(exe_dir / "cores" / f"{opts['core']}_libretro.dll")]
    for port, device in (opts.get("devices") or {}).items():
        out += ["-d", f"{port}:{device}"]
    if opts.get("crt"):
        preset = exe_dir / "shaders" / "ArcadeGuns-crt.slangp"
        preset.parent.mkdir(exist_ok=True)
        preset.write_text('#reference "shaders_slang/crt/crt-royale.slangp"\ngeom_mode_runtime = "0.0"\n'
                          'border_size = "0.0000001"\n', encoding="utf-8")
        out += ["--set-shader", str(preset)]
    return out


def ps_pad(south="FaceSouth", east="FaceEast", west="FaceWest", north="FaceNorth") -> dict:
    """The first controller as a PlayStation one, in PCSX2's names; DuckStation calls the four buttons A, B, X, Y."""
    names = {**{k: f"DPad{k}" for k in ("Up", "Down", "Left", "Right")}, "Cross": south, "Circle": east,
             "Square": west, "Triangle": north, "Start": "Start", "Select": "Back", "L1": "LeftShoulder",
             "R1": "RightShoulder", "L2": "+LeftTrigger", "R2": "+RightTrigger",
             "LUp": "-LeftY", "LDown": "+LeftY", "LLeft": "-LeftX", "LRight": "+LeftX"}
    return {k: f"SDL-0/{v}" for k, v in names.items()}


# -- DuckStation: Pointer-0, Pointer-1... are the mice sorted by device path

def duckstation(exe_dir: Path, players: list, mice: list, opts: dict) -> list:
    """opts: {"gun": "GunCon" or "Justifier"}. The pedal (right click) is the gun's A, middle click its B or Start."""
    ini = exe_dir / "settings.ini"
    order = sorted(mice)
    paths = [p for p in paths_of(players, mice) if p]
    set_ini(ini, "Main", {"SetupWizardIncomplete": "false", "ConfirmPowerOff": "false", "SaveStateOnExit": "false"})
    set_ini(ini, "AutoUpdater", {"CheckAtStartup": "false"})
    set_ini(ini, "InputSources", {"RawInput": "true" if paths else "false", "SDL": "true"})
    set_ini(ini, "GPU", {"Renderer": "D3D11"})  # the CRT filter's way in
    kind = opts.get("gun", "GunCon")
    for i in range(2):
        if i and len(paths) < 2:  # a controller in the empty port
            set_ini(ini, "Pad2", {"Type": "AnalogController", **ps_pad("A", "B", "X", "Y")})
            continue
        ptr = f"Pointer-{order.index(paths[i]) if i < len(paths) else 0}"
        v = {"Type": kind, "Pointer": ptr, "Trigger": f"{ptr}/LeftButton"}
        if kind == "GunCon":
            v |= {"A": [f"{ptr}/RightButton", f"SDL-{i}/Start"], "B": [f"{ptr}/MiddleButton", f"SDL-{i}/Back"]}
        else:
            v |= {"Start": [f"{ptr}/MiddleButton", f"SDL-{i}/Start"], "Back": [f"{ptr}/RightButton", f"SDL-{i}/Back"]}
        set_ini(ini, f"Pad{i + 1}", v | {"CrosshairScale": 1 if opts.get("crosshair") else 0.0001})  # no "off" there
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
    # the gun's own D-pad and Select, or the desk keyboard: some games ask yes or no with them
    for name, key in (("Up", "Up"), ("Down", "Down"), ("Left", "Left"), ("Right", "Right"), ("Select", "5"),
                      ("B", "B"), ("C", "C")):
        pad = {"Select": "Back", "B": "FaceWest", "C": "FaceNorth"}.get(name, "DPad" + name)
        v[f"guncon2_{name}"] = [f"Keyboard/{key}", f"SDL-0/{pad}"]
    usb = opts.get("usb", 1)
    set_ini(ini, f"USB{usb}", v)
    set_ini(ini, f"USB{3 - usb}", {"Type": "None"})
    set_ini(ini, "InputSources", {"Keyboard": "true", "Mouse": "true", "SDL": "true"})
    set_ini(ini, "Pad1", {"Type": "DualShock2", **ps_pad()})  # the gun is on USB: the controller has its own port
    set_ini(ini, "EmuCore/GS", {"Renderer": 3})  # Direct3D 11, the CRT filter's way in
    set_ini(ini, "MemoryCards", {"Slot1_Enable": "true", "Slot1_Filename": "ArcadeGuns.ps2"})
    ps2_memory_card(exe_dir / "memcards" / "ArcadeGuns.ps2")
    return []


def ps2_memory_card(folder: Path):
    """An empty, formatted memory card (PCSX2's folder kind): the games' own format question can't be answered
    with a gun. An existing one is left alone."""
    if folder.exists():
        return
    b = bytearray(b"\xff" * 0x2000)
    b[:0x154] = bytes(0x154)
    b[:28] = b"Sony PS2 Memory Card Format "
    b[28:35] = b"1.2.0.0"
    # page size, pages per cluster, pages per block, ...; clusters, first and last data cluster, root, spare blocks
    struct.pack_into("<HHHH", b, 0x28, 512, 2, 16, 0xFF00)
    struct.pack_into("<IIIIII", b, 0x30, 8192, 41, 8135, 0, 1023, 1022)
    struct.pack_into("<I", b, 0x50, 8)  # where the list of free clusters starts
    b[0xD0:0x150] = b"\xff" * 0x80  # no bad blocks
    b[0x150], b[0x151] = 2, 0x52  # a PS2 card, with error correction
    folder.mkdir(parents=True)
    (folder / "_pcsx2_superblock").write_bytes(b)


# -- Dolphin: the Windows cursor is the Wii Remote's pointer, so one gun

def dolphin(exe_dir: Path, players: list, mice: list, opts: dict) -> list:
    user = exe_dir / "User" / "Config"

    def pad(button):
        return f"`XInput/0/Gamepad:{button}`"

    set_ini(user / "Dolphin.ini", "Interface", {"ConfirmStop": "False", "CursorVisibility": 0})
    set_ini(user / "Dolphin.ini", "Display", {"Fullscreen": "True"})
    set_ini(user / "Dolphin.ini", "Analytics", {"PermissionAsked": "True", "Enabled": "False"})
    set_ini(user / "WiimoteNew.ini", "Wiimote1", {
        "Source": 1, "Device": "DInput/0/Keyboard Mouse", "Buttons/B": "`Click 0`", "Buttons/A": f"`Click 1` | {pad('Button A')}",
        "Buttons/+": f"`Click 2` | {pad('Start')}", "IR/Up": "`Cursor Y-`", "IR/Down": "`Cursor Y+`", "IR/Left": "`Cursor X-`",
        "IR/Right": "`Cursor X+`", "Extension": opts.get("extension", "None"),
        "D-Pad/Up": f"`UP` | {pad('Pad N')}", "D-Pad/Down": f"`DOWN` | {pad('Pad S')}",
        "D-Pad/Left": f"`LEFT` | {pad('Pad W')}", "D-Pad/Right": f"`RIGHT` | {pad('Pad E')}",
        "Buttons/-": f"`5` | {pad('Back')}", "Buttons/1": f"`Z` | {pad('Button X')}",
        "Buttons/2": f"`X` | {pad('Button Y')}", "Buttons/Home": f"`H` | {pad('Guide')}"})
    return []


def write_flat(path: Path, values: dict):
    path.write_text("".join(f'{k} = "{v}"\n' for k, v in values.items()), encoding="utf-8")


# -- PC ports with a setup of their own: {"setup": {"kind": "hotd3"}} in launcher.json

def set_keys(path: Path, values: dict, sep: str = " = "):
    """Like set_ini, for a settings file of "key = value" lines without sections (or the part before the first one)."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        text = ""
    lines, todo = text.splitlines(), dict(values)
    end = next((i for i, ln in enumerate(lines) if ln.strip().startswith("[")), len(lines))
    top = []
    for line in lines[:end]:
        m = re.match(r"\s*([^=;#]+?)\s*=", line)
        if m and m.group(1) in values:
            if m.group(1) in todo:
                top.append(f"{m.group(1)}{sep}{todo.pop(m.group(1))}")
            continue
        top.append(line)
    new = "\n".join([*top, *(f"{k}{sep}{v}" for k, v in todo.items()), *lines[end:]]) + "\n"
    if new != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(new, encoding="utf-8")


def flag(opts: dict, key: str) -> int:
    return 1 if opts.get(key) else 0


def hotd3(exe_dir: Path, players: list, mice: list, opts: dict) -> list:
    """One gun is the Windows cursor; two are told apart by their names."""
    v = {"renderer": "opengl", "fullscreen": 1, "crosshair": "on" if opts.get("crosshair") else "off", "outputs": 1,
         "cheat_offscreen_reload": 1, "check_updates": 0, "p1_aim": "mouse", "p1_start": "key:1,mouse:middle,pad:start",
         "p1_change": "key:E,pad:x", "p1_reload": "mouse:right,pad:lefttrigger", "p1_coin": "key:5,pad:back",
         "p2_aim": "pad", "p2_trigger": "pad:righttrigger,pad:rightshoulder", "p2_reload": "pad:lefttrigger,pad:leftshoulder",
         "p2_start": "key:2,pad:start"}
    paths = paths_of(players, mice)[:2]
    if len(paths) == 2:
        names = guns.mouse_names(mice)
        v |= {"p1_aim": f"raw:{names[paths[0]]}", "p2_aim": f"raw:{names[paths[1]]}", "p2_trigger": "mouse:left",
              "p2_reload": "mouse:right", "p2_start": "key:2,mouse:middle,pad:start"}
    set_keys(exe_dir / "settings.ini", v)
    return []


def nicovc2(exe_dir: Path, players: list, mice: list, opts: dict) -> list:
    paths = [p.lower() for p in paths_of(players, mice)[:2]]
    two = len(paths) == 2
    set_keys(exe_dir / "settings.ini", {
        "display_mode": "borderless", "second_mouse": 1, "edge_reload": 1, "gun_outputs": 1,
        "crosshairs": flag(opts, "crosshair"), "gun_p1": paths[0] if two else "", "gun_p2": paths[1] if two else ""})
    return []


CRISIS_FIRST_MOUSE = 9  # the number its settings give "a mouse by itself": which one is told by its key


def crisis_key(path: str) -> int:
    """How Crisis Launcher remembers a gun: a hash (FNV-1a) of its device path."""
    h = 2166136261
    for c in path.encode("ascii", "replace"):
        h = ((h ^ (c + 32 if 65 <= c <= 90 else c)) * 16777619) & 0xFFFFFFFF
    return h % 99999989 + 1


def crisis(exe_dir: Path, players: list, mice: list, opts: dict) -> list:
    paths = paths_of(players, mice)[:2]
    v = {"window_mode": 1, "resolution": 1, "crosshair": flag(opts, "crosshair"), "trail": 0}
    for i, seat in enumerate(("seat_one", "seat_two")):
        v[seat] = CRISIS_FIRST_MOUSE + i if i < len(paths) else 0
        v[seat + "_key"] = crisis_key(paths[i]) if i < len(paths) else 0
    for seat in ("bind", "bind2"):  # trigger, the pedal (or A), then B to start
        v |= {f"{seat}_trigger_1": 1, f"{seat}_action_1": 2, f"{seat}_action_2": 0x20, f"{seat}_start_1": 4}
    v["bind_start_2"] = 0x31
    set_keys(exe_dir / "games" / opts["game"] / "tc3_settings.ini", v)
    return []


def vnight(exe_dir: Path, players: list, mice: list, opts: dict) -> list:
    """Two guns: the game asks each player to pull the trigger once, to tell them apart."""
    path = exe_dir / ".vpn3" / "profile" / "Vampire-Night-installningar.json"
    try:
        old = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = {}
    new = {**old, "direct_fullscreen": True, "free_play": True, "cabinet_outputs": True, "start": -3,  # the B button
           "player_mode": 2 if len(players) > 1 else 0, "crt": "off"}  # its own CRT looks bend the picture
    if new != old:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(new, indent=2), encoding="utf-8")
    return []


def rewrithe(exe_dir: Path, players: list, mice: list, opts: dict) -> list:
    """The House of the Dead: ReWrithe (bin/hotd.exe): its settings are in the package's settings folder. Each gun is a
    mouse of its own; shooting off the screen reloads. Its own CRT looks, kept flat."""
    set_keys(exe_dir.parent / "settings" / "launcher.ini", {
        "fullscreen": 1, "updatecheck": 0, "edgereload": 1, "p1input": 0, "p2input": 0,
        "crt": "arcade" if opts.get("crt") else "off", "crt.curve": 0}, sep="=")
    return []


def hotd2re(exe_dir: Path, players: list, mice: list, opts: dict) -> list:
    """The House of the Dead 2 (hotd2-re): its own CRT looks, kept flat. A second gun is set in its Light Guns menu."""
    set_keys(exe_dir / "hotd2re_settings.ini", {"fullscreen": 1, "input": "mouse", "crt": flag(opts, "crt"),
                                                 "crt_curvature": 0}, sep="=")
    return []


SETUPS = {"mame": mame, "supermodel": supermodel, "flycast": flycast, "retroarch": retroarch,
          "duckstation": duckstation, "pcsx2": pcsx2, "dolphin": dolphin,
          "hotd3": hotd3, "nicovc2": nicovc2, "crisis": crisis, "vnight": vnight,
          "rewrithe": rewrithe, "hotd2re": hotd2re}


def prepare(kind: str | None, exe_dir: Path, players: list, mice: list, opts: dict | None = None) -> list:
    """Writes that emulator's settings; returns what to add to its command line."""
    fn = SETUPS.get(kind or "")
    return fn(exe_dir, players, mice, opts or {}) if fn else []
