"""Tests for the launcher, with pretend guns, ports and games in place of real ones.

Run: .venv\\Scripts\\python -m unittest test_launcher
"""
import os
import socket
import sys
import tempfile
import threading
import time
import json
import unittest
import zipfile
from pathlib import Path
from unittest import mock
from dataclasses import fields, replace

os.environ["SDL_VIDEODRIVER"] = "dummy"
import artwork  # noqa: E402
import pygame  # noqa: E402
import crt  # noqa: E402
import emusetup  # noqa: E402
import gunlink  # noqa: E402
import guns  # noqa: E402
import mods  # noqa: E402
import steam  # noqa: E402
import updater  # noqa: E402
import gun_launcher as gl  # noqa: E402

P1 = "VID_2341&PID_8042"
P2 = "VID_2341&PID_8043"
GUID = "#{378de44c-56ef-11d1-bc8c-00a0c91405dd}"
GUN1 = "\\\\?\\HID#VID_2341&PID_8042&MI_02&Col01#9&aaa&0&0000" + GUID
GUN2 = "\\\\?\\HID#VID_2341&PID_8043&MI_02&Col01#9&bbb&0&0000" + GUID
DESK = "\\\\?\\HID#VID_046D&PID_C547&MI_00#9&ccc&0&0000" + GUID
MICE = [GUN2, DESK, GUN1]  # as Windows may list them
LEFT, RIGHT, MIDDLE = 0, 1, 2
COMBO = [{"kind": "mouse", "device": "*", "index": 1}, {"kind": "mouse", "device": "*", "index": 2}]


def game(**k):
    return gl.Game(**{"id": "g", "title": "G", "system": "arcade", **k})


class Link:
    """A gun's serial port that only writes down what it is told."""

    def __init__(self):
        self.sent = []

    def send(self, *commands):
        self.sent += commands

    def close(self):
        self.sent.append("closed")


class GunStateTests(unittest.TestCase):
    def setUp(self):
        self.s = guns.GunState()

    def test_a_guns_mouse_and_keyboard_are_one_gun(self):
        self.assertEqual(guns.device_id(GUN1), P1)
        self.assertEqual(guns.device_id(GUN1.replace("MI_02&Col01", "MI_02&Col02")), P1)
        self.assertEqual(guns.device_id(DESK), DESK)  # anything else is known by its whole path
        self.assertEqual(guns.device_label(P2), "GUN4IR P2 (Pro Micro)")

    def test_presses_come_with_where_the_gun_points(self):
        self.s.mouse(P1, pos=(0.25, 0.5))
        self.s.mouse(P1, down=[LEFT])
        self.s.mouse(P1, down=[LEFT])  # still held: not a second shot
        self.s.mouse(P1, up=[LEFT])
        self.assertEqual(self.s.take_events(), [("down", P1, ("mouse", 0), (0.25, 0.5))])
        self.assertEqual(self.s.take_events(), [])

    def test_the_quit_combo_must_be_held_on_one_gun(self):
        self.s.mouse(P1, down=[RIGHT])
        self.s.mouse(P2, down=[MIDDLE])
        self.assertFalse(self.s.combo_down(COMBO))  # two people playing
        self.s.mouse(P2, down=[RIGHT])
        self.assertTrue(self.s.combo_down(COMBO))
        self.s.clear()
        self.assertFalse(self.s.combo_down(COMBO))
        self.assertFalse(self.s.combo_down([]))

    def test_who_is_player_one(self):
        self.assertEqual(guns.choose_players([], MICE), [P1, P2])  # by the number in their firmware
        self.assertEqual(guns.choose_players([P2, P1], MICE), [P2, P1])  # as set up
        self.assertEqual(guns.choose_players([P2, P1], [DESK, GUN1]), [P1])  # one gun is always player 1
        self.assertEqual(guns.choose_players([P2], [DESK, GUN1]), [P1])
        self.assertEqual(guns.choose_players([], [DESK]), [])


class FakePad:
    def __init__(self):
        self.buttons, self.axes, self.hat = set(), [0.0] * 6, (0, 0)

    def get_guid(self): return "pad"
    def get_numbuttons(self): return 16
    def get_numaxes(self): return 6
    def get_numhats(self): return 1
    def get_button(self, i): return i in self.buttons
    def get_axis(self, i): return self.axes[i]
    def get_hat(self, i): return self.hat


class PadTests(unittest.TestCase):
    """A controller beside the gun: its stick moves through the menu, View + Menu quits a game."""

    def setUp(self):
        self.pad, pads = FakePad(), gl.Pads()
        pads.by_iid[0] = self.pad
        self.m = gl.InputMapper(pads, gl.effective_bindings({}), guns.GunState())

    def test_the_stick_moves_like_the_d_pad(self):
        self.pad.axes[1] = -0.9  # up
        self.assertEqual(self.m.poll(0.016), ["up"])
        self.pad.axes[1] = 0.3  # not far enough
        self.assertEqual(self.m.poll(0.016), [])

    def test_two_pads_cannot_share_exit(self):
        other = FakePad()
        self.m.pads.by_iid[1] = other
        self.pad.buttons, other.buttons = {6}, {7}
        self.assertFalse(self.m.combo_down())
        self.m.bindings["exit_combo"] = [gl._button(2), gl._button(3)]
        self.pad.buttons, other.buttons = {2}, {3}
        self.assertFalse(self.m.combo_down())
        other.buttons.add(2)
        self.assertTrue(self.m.combo_down())

    def test_mapped_pad_uses_sdl_back_start(self):
        pad = FakePad()
        self.m.pads.controllers[0] = pad
        self.pad.buttons = {6, 7}
        self.assertFalse(self.m.combo_down())
        pad.buttons = {pygame.CONTROLLER_BUTTON_BACK, pygame.CONTROLLER_BUTTON_START}
        self.assertTrue(self.m.combo_down())
        self.m.pads.remove(0)
        self.assertFalse(self.m.combo_down())

    def test_view_and_menu_quit(self):
        self.pad.buttons = {6}
        self.assertFalse(self.m.combo_down())
        self.pad.buttons = {6, 7}
        self.assertTrue(self.m.combo_down())


class GunKeysTests(unittest.TestCase):
    """The coin key a gun's button presses, in games that take coins from the keyboard only."""

    def setUp(self):
        self.sent, self.front = [], True
        self.k = guns.GunKeys({"B": "5"}, lambda: self.front, lambda scan, down: self.sent.append((scan, down)))
        self.b = [("down", P1, ("mouse", MIDDLE), None)]

    def test_pressed_then_let_go(self):
        self.k.update(self.b, 1.0)
        self.k.update(self.b, 1.05)  # not again while it is down
        self.assertEqual(self.sent, [(6, True)])
        self.k.update([], 1.2)
        self.assertEqual(self.sent, [(6, True), (6, False)])

    def test_other_buttons_press_nothing(self):
        self.k.update([("down", P1, ("mouse", LEFT), None), ("down", P1, ("key", 0x31), None)], 1.0)
        self.assertEqual(self.sent, [])

    def test_never_typed_into_another_program(self):
        self.front = False
        self.k.update(self.b, 1.0)
        self.assertEqual(self.sent, [])

    def test_let_go_when_the_game_ends(self):
        self.k.update(self.b, 1.0)
        self.k.end()
        self.assertEqual(self.sent[-1], (6, False))

    def test_a_key_for_each_player(self):
        sent = []
        k = guns.GunKeys({"B": ["1", "2"]}, lambda: True, lambda scan, down: sent.append(scan), ["P1", "P2"])
        k.update([("down", "P2", guns.GUN_BUTTONS["B"], None)], 0)
        k.update([("down", "P1", guns.GUN_BUTTONS["B"], None)], 0)
        self.assertEqual(sent, [guns.SCAN_CODES["2"], guns.SCAN_CODES["1"]])


class GunLinkTests(unittest.TestCase):
    def test_modes_and_back(self):
        self.assertEqual(gunlink.mode_commands({"aspect": "4:3", "offscreen": "button", "nonsense": "x"}),
                         ["M3.1", "M1.2"])
        self.assertEqual(gunlink.restore_commands({"aspect": "4:3"}), ["M3.0"])  # only what the game changed
        self.assertEqual(gunlink.restore_commands({"offscreen": "button"}, {"offscreen": "normal"}), ["M1.3"])
        self.assertEqual(gunlink.restore_commands(None), [])

    def test_whose_recoil_it_is(self):
        for name, player in (("Player1_Gun_Recoil", 1), ("Player2_Gun_Recoil", 2), ("P3_Gun_Recoil", 3),
                             ("Left_Gun_Recoil", 1), ("Right_Gun_Recoil", 2), ("recoil1", 2),
                             ("Player1_Recoil_Piston", 1), ("P1_Start_lamp", None), ("Left_Gun_Green_Led", None)):
            self.assertEqual(gunlink.recoil_player(name), player, name)
        self.assertEqual(gunlink.recoil_player("gun_recoil", {"gun_recoil": 1}), 1)
        self.assertIsNone(gunlink.recoil_player("Player1_Gun_Recoil", {"gun_recoil": 1}))

    def test_a_slow_gun_drops_recoil_and_a_missing_port_is_quiet(self):
        said = []

        def no_port(name):
            raise OSError("not there")

        g = gunlink.SerialGun("COM9", said.append, no_port)
        g.send(*["F0.2.0"] * 200)
        g.close()
        self.assertFalse(g.thread.is_alive())
        self.assertIn("COM9", said[0])

    def test_commands_reach_the_port_in_order(self):
        wrote = []

        class Port:
            def __init__(self, name): wrote.append(name)
            def write(self, data): wrote.append(data)
            def close(self): wrote.append("closed")

        g = gunlink.SerialGun("COM5", opener=Port)
        g.send("M3.1", "S0")
        g.close()
        self.assertEqual(wrote, ["COM5", b"M3.1", b"S0", "closed"])


class SessionTests(unittest.TestCase):
    def session(self, recoil="game", rumble=True, feedback={"kind": "windows"}, gun=None):  # noqa: B006
        self.links = {1: Link(), 2: Link()}
        return gunlink.GunSession(self.links, gun, feedback, recoil, rumble, listeners=False)

    def test_the_gun_keeps_its_own_recoil_until_the_game_takes_over(self):
        s = self.session(gun={"aspect": "4:3"})
        s.signal("Player1_Gun_Recoil", 1)  # a game's self test as it starts
        s.signal("Player1_Gun_Recoil", 0)
        self.assertEqual(self.links[1].sent, ["M3.1"])
        s.signal("Player2_Gun_Recoil", 1)
        self.assertEqual(self.links[1].sent, ["M3.1", "S0", "S1"])
        self.assertEqual(self.links[2].sent, ["M3.1", "S0", "S1", "F0.2.0", "F1.2.0"])
        s.end()
        self.assertEqual(self.links[1].sent[-2:], ["E", "M3.0"])

    def test_automatic_fire_repeats_while_the_signal_is_held(self):
        s = self.session()
        with mock.patch.object(gunlink.time, "monotonic", lambda: self.now):
            self.now = 1.0
            for v in (1, 0, 1):
                s.signal("Player1_Gun_Recoil", v)
            n = self.links[1].sent.count("F0.2.0")
            for _ in range(10):
                self.now += 0.08
                s.update()
            self.assertEqual(self.links[1].sent.count("F0.2.0"), n + 10)
            s.signal("Player1_Gun_Recoil", 0)
            self.now += 1
            s.update()
            self.assertEqual(self.links[1].sent.count("F0.2.0"), n + 10)

    def test_the_menus_choices(self):
        s = self.session(recoil="off", rumble=False)
        self.assertEqual(self.links[1].sent, ["S0", "S1"])
        s.end()
        self.assertEqual(self.links[1].sent, ["S0", "S1", "E"])
        s = self.session(recoil="trigger")
        for v in (1, 0, 1, 0, 1):
            s.signal("Player1_Gun_Recoil", v)
        s.end()
        self.assertNotIn("S0", self.links[1].sent)  # the gun's own recoil, whatever the game says

    def test_rumble_off_leaves_the_games_recoil(self):
        s = self.session(rumble=False)
        for v in (1, 0, 1):
            s.signal("Player1_Gun_Recoil", v)
        self.assertEqual(self.links[1].sent, ["S1", "S0", "F0.2.0"])

    def test_signals_over_the_network(self):
        heard = []
        with socket.create_server(("127.0.0.1", 0)) as server:
            net = gunlink.NetworkOutputs(lambda n, v: heard.append((n, v)), server.getsockname()[1]).start()
            server.settimeout(3)
            c, _ = server.accept()
            c.sendall(b"mame_start = timecrs2\rgun_rec")
            c.sendall(b"oil = 1\rgun_recoil = 0\r")
            until = time.monotonic() + 3
            while len(heard) < 3 and time.monotonic() < until:
                time.sleep(0.01)
            c.close()
            net.stop()
        self.assertEqual(heard[-2:], [("gun_recoil", 1), ("gun_recoil", 0)])
        self.assertFalse(net.thread.is_alive())


class EmulatorSetupTests(unittest.TestCase):
    """Player 1's gun must be player 1 in every emulator, however Windows lists the guns."""

    def setUp(self):
        self.d = Path(tempfile.mkdtemp())

    def run_setup(self, kind, players=(P1, P2), mice=MICE, **opts):
        return emusetup.prepare(kind, self.d, list(players), list(mice), opts)

    def ini(self, name):
        out, sec = {}, ""
        for line in (self.d / name).read_text("utf-8").splitlines():
            if line.startswith("["):
                sec = line.strip("[] ")
            elif "=" in line:
                k, _, v = line.partition("=")
                out[sec, k.strip()] = v.strip().strip('"')
        return out

    def test_set_keys_leaves_the_sections_alone(self):
        f = self.d / "a.ini"
        f.write_text("a = 1\n; a = 5\nb=2\n[x]\na = 3\n", "utf-8")
        emusetup.set_keys(f, {"a": 9, "c": 4})
        self.assertEqual(f.read_text("utf-8"), "a = 9\n; a = 5\nb=2\nc = 4\n[x]\na = 3\n")

    def test_hotd3_names_both_guns(self):
        self.run_setup("hotd3", (P1,))
        self.assertEqual(self.ini("settings.ini")["", "p1_aim"], "mouse")
        with mock.patch.object(guns, "product_name", lambda p: ""):
            self.run_setup("hotd3")
        ini, names = self.ini("settings.ini"), guns.mouse_names(MICE, lambda p: "")
        path = dict(zip((P1, P2), emusetup.paths_of([P1, P2], MICE)))
        self.assertEqual(ini["", "p1_aim"], "raw:" + names[path[P1]])
        self.assertEqual(ini["", "p2_aim"], "raw:" + names[path[P2]])
        self.assertEqual(ini["", "p2_trigger"], "mouse:left")

    def test_two_guns_of_one_name_are_numbered_by_path(self):
        self.assertEqual(guns.mouse_names(["b#VID_2341&PID_8043", "a#VID_2341&PID_8042"], lambda p: "Gun"),
                         {"a#VID_2341&PID_8042": "Gun", "b#VID_2341&PID_8043": "Gun #2"})

    def test_nicovc2_and_crisis_by_device_path(self):
        paths = emusetup.paths_of([P1, P2], MICE)
        self.run_setup("nicovc2")
        ini = self.ini("settings.ini")
        self.assertEqual([ini["", "gun_p1"], ini["", "gun_p2"]], [p.lower() for p in paths])
        (self.d / "games" / "tc3").mkdir(parents=True)
        self.run_setup("crisis", game="tc3")
        ini = self.ini("games/tc3/tc3_settings.ini")
        self.assertEqual(ini["", "seat_two_key"], str(emusetup.crisis_key(paths[1])))
        self.assertEqual(emusetup.crisis_key("A"), emusetup.crisis_key("a"))
        self.run_setup("crisis", (P1,), game="tc3")
        self.assertEqual(self.ini("games/tc3/tc3_settings.ini")["", "seat_two"], "0")

    def test_vampire_night_keeps_its_other_settings(self):
        f = self.d / ".vpn3" / "profile" / "Vampire-Night-installningar.json"
        f.parent.mkdir(parents=True)
        f.write_text('{"difficulty": 3}', "utf-8")
        self.run_setup("vnight")
        got = json.loads(f.read_text("utf-8"))
        self.assertEqual((got["difficulty"], got["player_mode"], got["cabinet_outputs"]), (3, 2, True))
        self.assertEqual((got["crt"], got["start"]), ("off", -3))  # its own CRT looks are curved: the shots would miss

    def test_vampire_night_before_its_first_start(self):
        self.run_setup("vnight", (P1,))
        got = json.loads((self.d / ".vpn3" / "profile" / "Vampire-Night-installningar.json").read_text("utf-8"))
        self.assertEqual((got["player_mode"], got["direct_fullscreen"], got["free_play"]), (0, True, True))

    def test_house_of_the_dead_ports_keep_their_crt_flat(self):
        (self.d / "bin").mkdir()
        emusetup.prepare("rewrithe", self.d / "bin", [P1], MICE, {"crt": True})
        got = self.ini("settings/launcher.ini")
        self.assertEqual((got["", "crt"], got["", "crt.curve"], got["", "updatecheck"]), ("arcade", "0", "0"))
        self.run_setup("hotd2re", crt=False)
        got = self.ini("hotd2re_settings.ini")
        self.assertEqual((got["", "crt"], got["", "crt_curvature"], got["", "fullscreen"]), ("0", "0", "1"))

    def test_set_keys_without_sections(self):
        f = self.d / "rda.ini"
        f.write_text("a=1\nb=2\n", encoding="utf-8")
        emusetup.set_keys(f, {"b": 3, "c": 4}, sep="=")
        self.assertEqual(f.read_text("utf-8"), "a=1\nb=3\nc=4\n")

    def test_set_ini_changes_only_its_keys(self):
        f = self.d / "a.ini"
        f.write_text("; mine\n[ Global ]\nX = 1\nKeep = 2\n[Other]\nX = 9\n", encoding="utf-8")
        emusetup.set_ini(f, "Global", {"X": 5, "New": "a"})
        emusetup.set_ini(f, "Third", {"Y": 1})
        self.assertEqual(f.read_text("utf-8"),
                         "; mine\n[ Global ]\nX = 5\nKeep = 2\nNew = a\n[Other]\nX = 9\n\n[Third]\nY = 1\n")
        emusetup.set_ini(f, "Third", {"Y": ["a", "b"]})
        emusetup.set_ini(f, "Third", {"Y": ["a", "b"]})
        self.assertTrue(f.read_text("utf-8").endswith("[Third]\nY = a\nY = b\n"))

    def test_mame(self):
        args = self.run_setup("mame")
        text = (self.d / "ctrlr" / "ArcadeGuns.cfg").read_text("utf-8")
        self.assertIn('device="VID_2341&amp;PID_8042" controller="GUNCODE_1"', text)
        self.assertIn('device="VID_2341&amp;PID_8043" controller="GUNCODE_2"', text)
        self.assertIn("GUNCODE_1_BUTTON3", text)
        self.assertIn("rawinput", args)
        self.assertIn("-mouse", self.run_setup("mame", players=[]))  # no gun: the desk mouse plays

    def test_supermodel(self):
        self.run_setup("supermodel")
        v = self.ini("Config/Supermodel.ini")
        self.assertEqual(v["Global", "InputGunX"], "MOUSE1_XAXIS")  # the last in Windows' list
        self.assertEqual(v["Global", "InputGunX2"], "MOUSE3_XAXIS")
        self.assertEqual(v["Global", "InputSystem"], "rawinput")
        self.run_setup("supermodel", players=[P2])
        v = self.ini("Config/Supermodel.ini")
        self.assertEqual((v["Global", "InputGunX"], v["Global", "InputGunX2"]), ("MOUSE3_XAXIS", "NONE"))

    def test_flycast(self):
        self.run_setup("flycast")
        v = self.ini("emu.cfg")
        port = {k[1]: x for k, x in v.items() if k[1].startswith("maple_raw_mouse_")}
        self.assertEqual(port["maple_raw_mouse_" + GUN1[8:]], "0")
        self.assertEqual(port["maple_raw_mouse_" + GUN2[8:]], "1")
        self.assertEqual(port["maple_raw_mouse_" + DESK[8:]], "3")
        self.assertEqual((v["input", "device2"], v["window", "fullscreen"]), ("7", "yes"))
        self.run_setup("flycast", players=[P1])
        self.assertEqual(self.ini("emu.cfg")["input", "device2"], "10")

    def test_retroarch(self):
        args = self.run_setup("retroarch", core="snes9x", devices={"2": 260}, gun_ports=[2],
                              core_options={"snes9x_lightgun_mode": "Lightgun"})
        v = self.ini("ArcadeGuns.cfg")
        self.assertEqual(v["", "input_player2_mouse_index"], "0")
        self.assertEqual(v["", "input_player1_mouse_index"], "0")  # the same gun is the pad's start button
        self.assertEqual(args[-2:], ["-d", "2:260"])
        self.assertEqual(self.ini("ArcadeGuns-core-options.cfg")["", "snes9x_lightgun_mode"], "Lightgun")
        self.run_setup("retroarch", core="mednafen_saturn", gun_ports=[1, 2])
        v = self.ini("ArcadeGuns.cfg")
        self.assertEqual((v["", "input_player1_mouse_index"], v["", "input_player2_mouse_index"]), ("0", "2"))

    def test_duckstation(self):
        self.run_setup("duckstation")
        v = self.ini("settings.ini")
        order = sorted(MICE)
        self.assertEqual(v["Pad1", "Pointer"], f"Pointer-{order.index(GUN1)}")
        self.assertEqual(v["Pad2", "Trigger"], f"Pointer-{order.index(GUN2)}/LeftButton")
        self.assertEqual(v["Pad1", "Type"], "GunCon")
        self.run_setup("duckstation", players=[P1], gun="Justifier")
        v = self.ini("settings.ini")
        self.assertEqual((v["Pad1", "Type"], v["Pad2", "Type"]), ("Justifier", "AnalogController"))
        self.assertEqual((v["Pad2", "Cross"], v["Pad2", "Up"]), ("SDL-0/A", "SDL-0/DPadUp"))

    def test_pcsx2_and_dolphin(self):
        self.run_setup("pcsx2", usb=2)
        v = self.ini("inis/PCSX2.ini")
        self.assertEqual((v["USB2", "Type"], v["USB1", "Type"]), ("guncon2", "None"))
        self.assertEqual((v["USB2", "guncon2_Start"], v["USB2", "guncon2_Up"]), ("Pointer-0/MiddleButton", "SDL-0/DPadUp"))
        self.assertEqual((v["Pad1", "Type"], v["Pad1", "Cross"]), ("DualShock2", "SDL-0/FaceSouth"))
        card = self.d / "memcards" / "ArcadeGuns.ps2" / "_pcsx2_superblock"
        self.assertTrue(card.read_bytes().startswith(b"Sony PS2 Memory Card Format 1.2.0.0"))
        self.assertEqual(card.stat().st_size, 0x2000)
        card.write_bytes(b"yours")
        self.run_setup("pcsx2")
        self.assertEqual(card.read_bytes(), b"yours")
        self.run_setup("dolphin")
        self.assertEqual(self.ini("User/Config/WiimoteNew.ini")["Wiimote1", "Buttons/B"], "`Click 0`")

    def test_every_emulator_in_the_config_has_its_setup(self):
        for i, e in gl.load_config().emulators.items():
            self.assertIn(e["setup"], emusetup.SETUPS, i)


class CrtTests(unittest.TestCase):
    def setUp(self):
        self.exe, self.rs = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        (self.rs / "ReShade64.dll").write_bytes(b"x crosire x")
        self.opts = {"dll": "opengl32.dll", "lines": 240}

    def test_on_then_off(self):
        self.assertTrue(crt.apply(self.exe, self.rs, self.opts, True, 1440))
        self.assertTrue((self.exe / "opengl32.dll").is_file())
        preset = (self.exe / crt.PRESET).read_text()
        self.assertIn("scanline_thickness=6\n", preset)
        self.assertIn("geom_mode_runtime=0\n", preset)  # flat, or the shots miss
        self.assertFalse(crt.apply(self.exe, self.rs, self.opts, False, 1440))
        self.assertFalse((self.exe / "opengl32.dll").exists())

    def test_not_for_every_game(self):
        self.assertFalse(crt.apply(self.exe, self.rs, {**self.opts, "lines": 0}, True, 1440))
        self.assertFalse(crt.apply(self.exe, self.rs, None, True, 1440))
        self.assertEqual(list(self.exe.iterdir()), [])

    def test_someone_elses_dll_is_left_alone(self):
        (self.exe / "opengl32.dll").write_bytes(b"mesa")
        self.assertFalse(crt.apply(self.exe, self.rs, self.opts, True, 1440))
        self.assertFalse(crt.apply(self.exe, self.rs, self.opts, False, 1440))
        self.assertEqual((self.exe / "opengl32.dll").read_bytes(), b"mesa")

    def test_32_bit_programs_and_folders_below(self):
        (self.rs / "ReShade32.dll").write_bytes(b"y crosire y")
        (self.exe / "game").mkdir()
        self.assertTrue(crt.apply(self.exe, self.rs, {**self.opts, "bits": 32, "dir": "game"}, True, 1440))
        self.assertEqual((self.exe / "game" / "opengl32.dll").read_bytes(), b"y crosire y")
        self.assertTrue((self.exe / "game" / "ReShade.ini").is_file())

    def test_lines_fit_the_screen(self):
        self.assertEqual([crt.thickness(h, n) for h, n in ((1080, 240), (1440, 480), (2160, 240), (720, 480))],
                         [4, 3, 9, 2])

    def test_only_games_of_the_crt_era(self):
        cfg = gl.load_config()
        for g in cfg.games:
            for vid, _, e in gl.game_versions(g, cfg.emulators):
                if e.emulator or e.exe:
                    # Wii games and the ports that draw with Vulkan, where ReShade can't go without an install,
                    # say {"lines": 0} themselves
                    self.assertEqual(bool(gl.crt_of(e, cfg.emulators).get("lines")),
                                     e.emulator != "dolphin" and e.crt != {"lines": 0}, f"{g.id} {vid}")


class GunSetupTests(unittest.TestCase):
    def setUp(self):
        self.s = guns.GunState()
        self.L = gl.GunSetup(self.s)

    def go(self, seconds=1.0):
        for _ in range(int(seconds * 20)):
            self.L.update(0.05)

    def click(self, dev, *buttons):
        self.s.mouse(dev, down=buttons)
        self.L.update(0.05)
        self.s.mouse(dev, up=buttons)
        self.L.update(0.05)

    def test_two_guns_and_a_combo(self):
        self.click(P2, LEFT)
        self.go()
        self.click(P1, LEFT)
        self.go()
        self.click(P1, RIGHT)  # one button alone isn't a combo
        self.assertFalse(self.L.done)
        self.click(P1, LEFT, RIGHT)
        self.assertTrue(self.L.done)
        self.assertEqual(self.L.players, [P2, P1])
        self.assertEqual([b["index"] for b in self.L.combo], [0, 1])

    def test_one_gun_shoots_twice(self):
        self.click(P1, LEFT)
        self.go()
        self.click(P1, LEFT)
        self.assertEqual((self.L.players, self.L.step), ([P1], 2))

    def test_steps_time_out_and_change_nothing(self):
        self.go(50)
        self.assertTrue(self.L.done)
        self.assertEqual((self.L.players, self.L.combo), ([], None))


class PointingTests(unittest.TestCase):
    """The whole menu from the gun: shoot a card, shoot off-screen for back, B for the next system."""

    @classmethod
    def setUpClass(cls):
        gl.pygame.init()

    def setUp(self):
        self.app = gl.App(headless=True)
        self.app.view = "grid"
        self.app.tab, self.app.sel, self.app.first_row = 0, {}, {}
        self.app.save_state = lambda: None
        self.started = []
        self.app.launch = lambda g: self.started.append(g.id)
        self.app.draw(0.016)

    def step(self):
        self.app.update(0.016)
        self.app.draw(0.016)

    def test_shoot_a_card_to_start_it(self):
        x = gl.GRID_LEFT + 2 * (gl.TILE_W + gl.GAP_X) + gl.TILE_W // 2
        y = gl.GRID_TOP + gl.ROW_STEP + gl.TILE_H // 2
        self.app.shoot((x, y), 1)
        self.step()
        self.assertEqual(self.started, [self.app.config.games[gl.COLS + 2].id])

    def test_off_screen_is_back_and_b_is_the_next_system(self):
        self.app.state = "menu"
        self.app.draw(0.016)
        self.app.shoot((0, gl.H - 1), 1)  # where the gun's corner shot lands
        self.step()
        self.assertEqual((self.app.state, self.started), ("browse", []))
        self.app.shoot((600, 300), 2)
        self.step()
        self.assertEqual((self.app.tab, self.started), (1, []))

    def test_shots_just_after_a_game_start_nothing(self):
        self.app.ignore_shots = 1.0
        self.app.shoot((gl.GRID_LEFT + 20, gl.GRID_TOP + 20), 1)
        self.step()
        self.assertEqual(self.started, [])

    def test_every_tab_is_on_the_screen_when_chosen(self):
        app = self.app
        for i in range(len(app.tabs)):
            app.go_tab(i)
            app.draw(0.016)
            self.assertTrue(app.hits)


class FakeProc:
    def __init__(self):
        self.pid, self.code = 4242, None

    def poll(self):
        return self.code

    def wait(self, timeout=None):
        return self.code


class RunningTests(unittest.TestCase):
    """A pretend game, from its start to the quit combo."""

    def setUp(self):
        gl.pygame.init()
        self.app = app = gl.App(headless=True)
        app.set_window_visible = lambda v: None
        app.find_guns = lambda say=False: None
        app.players, app.mice = [P1], MICE
        self.proc, self.killed, self.keys = FakeProc(), [], []
        self.link = Link()

        def kill(proc):
            self.killed.append(proc)
            proc.code = 1

        def links():
            app.links = {1: self.link}

        app.open_links = links
        app.headless = False
        for p in (mock.patch.object(gl.subprocess, "Popen", lambda cmd, cwd=None: self.proc),
                  mock.patch.object(gl, "kill_tree", kill),
                  mock.patch.object(gl, "prepare_launch", lambda plan: []),
                  mock.patch.object(gl, "log", lambda m: None),
                  mock.patch.object(gl.emusetup, "prepare", lambda *a: ["-setup"]),
                  mock.patch.object(gl.artwork, "in_front", lambda pid: True),
                  mock.patch.object(gl.gunlink.WindowOutputs, "start", lambda s: s),
                  mock.patch.object(gl.gunlink.NetworkOutputs, "start", lambda s: s),
                  mock.patch.object(gl.gunlink.NetworkOutputs, "stop", lambda s: None),
                  mock.patch.object(gl, "plan_launch",
                                    lambda g, e: gl.LaunchPlan(["x.exe"], Path("."), None, None))):
            p.start()
            self.addCleanup(p.stop)

    def start(self, gid):
        self.app.launch(next(g for g in self.app.config.games if g.id == gid))
        self.assertEqual(self.app.state, "running")
        if self.app.gun_keys:
            self.app.gun_keys.send = lambda scan, down: self.keys.append((scan, down))

    def test_hold_the_combo_to_quit(self):
        self.start("ptblank2")
        self.assertEqual(self.link.sent, ["M3.1"])
        self.app.guns.mouse(P1, down=[RIGHT, MIDDLE])
        for _ in range(10):
            self.app.update(0.1)
        self.assertEqual(self.killed, [])  # not yet
        for _ in range(10):
            self.app.update(0.1)
        self.assertEqual((self.killed, self.app.state), ([self.proc], "browse"))
        self.assertEqual(self.link.sent, ["M3.1", "M3.0", "closed"])

    def test_letting_go_starts_the_count_again(self):
        self.start("ptblank2")
        for _ in range(4):
            self.app.guns.mouse(P1, down=[RIGHT, MIDDLE])
            for _ in range(8):
                self.app.update(0.1)
            self.app.guns.mouse(P1, up=[RIGHT, MIDDLE])
            self.app.update(0.1)
        self.assertEqual(self.killed, [])

    def test_the_coin_key(self):
        self.start("timecrs2")
        self.app.guns.mouse(P1, down=[MIDDLE])
        self.app.update(0.02)
        self.assertEqual(self.keys, [(guns.SCAN_CODES["5"], True)])
        self.proc.code = 0  # the game ends by itself
        self.app.update(0.02)
        self.assertEqual(self.keys[-1], (guns.SCAN_CODES["5"], False))
        self.assertEqual(self.app.state, "browse")


class SteamTests(unittest.TestCase):
    def test_the_banner_of_its_page(self):
        art = Path(tempfile.mkdtemp())
        jpg = art / "x.jpg"
        pygame.image.save(pygame.Surface((46, 21)), str(jpg))
        pages = {steam.DETAILS.format(5): b'{"5": {"data": {"header_image": "https://x/h.jpg"}}}',
                 "https://x/h.jpg": jpg.read_bytes()}
        out = artwork.download_steam(art, "steam-5", 5, pages.get)
        self.assertEqual(pygame.image.load(str(out)).get_size(), (46, 21))
        self.assertIsNone(artwork.download_steam(art, "steam-6", 6, pages.get))

    def setUp(self):
        self.steam = Path(tempfile.mkdtemp())
        lib = self.steam / "lib"
        (self.steam / "steamapps").mkdir()
        (lib / "steamapps" / "common" / "My Game").mkdir(parents=True)
        (self.steam / "steam.exe").write_bytes(b"")
        path = str(lib).replace("\\", "\\\\")
        (self.steam / "steamapps" / "libraryfolders.vdf").write_text(f'"0" {{ "path" "{path}" }}', "utf-8")
        self.manifest = lib / "steamapps" / "appmanifest_5.acf"
        self.manifest.write_text('"installdir"  "My Game"\n"StateFlags"  "4"', "utf-8")
        self.folder = lib / "steamapps" / "common" / "My Game"

    def test_found_in_any_library_once_complete(self):
        self.assertEqual(steam.game_dir(5, self.steam), self.folder)
        self.assertIsNone(steam.game_dir(6, self.steam))
        self.manifest.write_text('"installdir"  "My Game"\n"StateFlags"  "1026"', "utf-8")  # still downloading
        self.assertIsNone(steam.game_dir(5, self.steam))

    def test_plan_is_the_game_or_its_page(self):
        with mock.patch.object(steam, "steam_dir", lambda: self.steam):
            self.assertTrue(gl.plan_launch(game(steam=5), {}).ready)
            plan = gl.plan_launch(game(steam=6), {})
        self.assertFalse(plan.ready)
        self.assertEqual(plan.url, "https://store.steampowered.com/app/6/")

    def test_existing_game_is_left_alone(self):
        start = mock.Mock()
        with self.assertRaises(OSError):
            steam.SteamRun(5, self.folder, self.steam, lambda d: [7], popen=start)
        start.assert_not_called()

    def test_steam_quit_requires_current_app_and_live_process(self):
        log = self.steam / "logs" / "gameprocess_log.txt"
        log.parent.mkdir()
        log.write_text("AppID 5 adding PID 1\n")
        live = []
        run = steam.SteamRun(5, self.folder, self.steam, lambda d: live, popen=mock.Mock())
        live.extend([1, 2, 3, 4, 6])
        with log.open("a") as f:
            f.write("AppID 50 adding PID 2\nAppID 5 adding PID 3\nAppID 5 no longer tracking PID 3\n"
                    "AppID 5 adding PID 4 as a tracked process\nAppID 5 adding PID 7\n")
        with mock.patch.object(steam, "_stop_game", return_value=True) as stop:
            self.assertTrue(run.close())
            run.close()
            stop.assert_called_once_with(4, self.folder, run.since)

    def test_steam_quit_without_evidence_leaves_processes_alone(self):
        for log in ("", "AppID 5 adding PID 8\nRemove 5 from running list\nAppID 5 adding PID 8\n"):
            live = []
            run = steam.SteamRun(5, self.folder, self.steam, lambda d: live, popen=mock.Mock())
            live.append(8)
            if log:
                run.log.parent.mkdir()
                run.log.write_text(log)
            with mock.patch.object(steam, "_stop_game") as stop:
                self.assertFalse(run.close())
                stop.assert_not_called()

    def test_runs_until_nothing_of_it_is_left(self):
        t, pids, cmds = [0.0], [], []
        run = steam.SteamRun(5, self.folder, self.steam, lambda d: list(pids), lambda: t[0], lambda c, cwd: cmds.append(c))
        self.assertEqual(cmds[0][1:], ["-applaunch", "5"])

        def at(s):
            t[0] = s
            return run.poll()
        self.assertIsNone(at(60))  # Steam is still starting
        pids[:] = [42]
        self.assertIsNone(at(62))
        self.assertEqual(run.pid, 42)
        pids.clear()
        self.assertIsNone(at(64))
        self.assertEqual(at(66), 0)

    def test_gives_up_when_steam_never_starts_it(self):
        t = [0.0]
        run = steam.SteamRun(5, self.folder, self.steam, lambda d: [], lambda: t[0], lambda c, cwd: None)
        t[0] = steam.SteamRun.START + 1
        self.assertEqual(run.poll(), 0)


class VersionTests(unittest.TestCase):
    """Each way to play a game says its own; nothing carries over from the entry it belongs to."""

    OWN = dict(names=["X"], untested=True, setup={"gun": "Justifier"}, keys={"B": "5"}, crt={"lines": 1}, extra_args=["-x"], note="n", steam=5,
               recoil="signal", feedback={"kind": "network"}, gun={"aspect": "4:3"}, controls="c", players=1,
               roms=[{"file": "a"}], multiplayer={"local": "2"})
    PORT_ONLY = dict(emulator="mame", rom="r", args=["-a"], cwd="c", url="u", source="s", builds={"b": {}})

    def versions(self, **v):
        g = game(**self.OWN, **self.PORT_ONLY, exe="PC/main.exe", versions=[{"id": "v", "label": "V", **v}])
        return dict((i, e) for i, _, e in gl.game_versions(g, {"mame": {"name": "MAME"}}))

    def test_another_emulator(self):
        e = self.versions(emulator="duckstation")["v"]
        default = game()
        for f in (*self.OWN, *self.PORT_ONLY, "exe"):
            if f != "emulator":
                self.assertEqual(getattr(e, f), getattr(default, f), f)
        self.assertEqual(e.emulator, "duckstation")

    def test_a_port(self):
        e = self.versions(exe="PC/x.exe")["v"]
        default = game()
        for f in (*self.OWN, *self.PORT_ONLY):
            if f != "multiplayer":
                self.assertEqual(getattr(e, f), getattr(default, f), f)
        self.assertIsNone(e.multiplayer)
        self.assertEqual(e.exe, "PC/x.exe")

    def test_every_field_is_accounted_for(self):
        """A new Game field has to be added to the resets, or here."""
        shared = {"id", "title", "system", "year", "exe", "versions", "version_label", "libretro", "capture_after",
                  "default"}
        self.assertEqual({f.name for f in fields(gl.Game)} - shared, {*self.OWN, *self.PORT_ONLY})

    def test_what_a_version_says_is_used(self):
        e = self.versions(emulator="duckstation", names=["Y"], players=2, controls="mine")["v"]
        self.assertEqual((e.names, e.players, e.controls), (["Y"], 2, "mine"))

    def test_modes_keys_and_signals(self):
        emus = {"mame": {"gun": {"aspect": "4:3"}, "keys": {"B": "A"}, "feedback": {"kind": "windows"}}}
        g = game(emulator="mame", gun={"pedal": "separate"}, recoil="signal")
        self.assertEqual(gl.gun_modes(g, emus), {"aspect": "4:3", "pedal": "separate"})
        self.assertEqual(gl.gun_keys(g, emus), {"B": "A"})
        self.assertEqual(gl.gun_keys(replace(g, keys={"B": "5"}), emus), {"B": "5"})
        self.assertEqual(gl.feedback_of(g, emus), {"kind": "windows"})
        self.assertIsNone(gl.feedback_of(replace(g, recoil="trigger"), emus))

    def test_the_shipped_games(self):
        cfg = gl.load_config()
        ids = [g.id for g in cfg.games]
        self.assertEqual(len(ids), len(set(ids)))
        sources = {u["id"] for u in cfg.updates}
        for g in cfg.games:
            self.assertIn(g.system, {s["id"] for s in cfg.systems})
            for vid, label, e in gl.game_versions(g, cfg.emulators):
                at = f"{g.id} {vid}"
                self.assertTrue(label, at)
                self.assertIn(e.recoil, gl.RECOIL_LABELS, at)
                self.assertTrue(e.exe or e.url or e.steam or e.emulator in cfg.emulators, at)
                self.assertTrue(not e.source or e.source in sources, at)
                modes = gl.gun_modes(e, cfg.emulators)
                self.assertEqual(len(gunlink.mode_commands(modes)), len(modes), at)
                for b, k in gl.gun_keys(e, cfg.emulators).items():
                    self.assertIn(b, guns.GUN_BUTTONS, at)
                    for x in k if isinstance(k, list) else [k]:
                        self.assertIn(x, guns.SCAN_CODES, at)
                kind = (e.setup or {}).get("kind")
                self.assertTrue(not kind or kind in emusetup.SETUPS, at)
                gl.plan_launch(e, cfg.emulators)  # never raises


class NamedFileTests(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())

    def add(self, *names):
        for n in names:
            (self.d / n).parent.mkdir(parents=True, exist_ok=True)
            (self.d / n).write_bytes(b"")

    def find(self, *names):
        p = gl.find_named(list(names), [self.d], [".chd", ".cue", ".bin"])
        return p and p.name

    def test_found_by_its_title(self):
        self.add("House of the Dead 2, The (USA).chd", "House of the Dead, The (USA).chd")
        self.assertEqual(self.find("The House of the Dead"), "House of the Dead, The (USA).chd")
        self.assertEqual(self.find("The House of the Dead 2"), "House of the Dead 2, The (USA).chd")
        self.assertIsNone(self.find("Time Crisis"))

    def test_one_folder_deeper_and_the_cue_before_the_bin(self):
        self.add("Point Blank (USA)/Point Blank (USA).bin", "Point Blank (USA)/Point Blank (USA).cue")
        self.assertEqual(self.find("Point Blank"), "Point Blank (USA).cue")


class BrowseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        gl.pygame.init()
        cls.app = gl.App(headless=True)

    def setUp(self):
        self.app.state, self.app.tab, self.app.sel, self.app.first_row = "browse", 0, {}, {}
        self.app.view = "grid"

    def test_grid_moves_by_rows_and_scrolls(self):
        app = self.app
        n = len(app.tab_games())
        app.browse_action("down")
        self.assertEqual(app.sel[0], gl.COLS)
        for _ in range(3):
            app.browse_action("down")
        self.assertEqual(app.sel[0], 4 * gl.COLS)
        self.assertEqual(app.first_row[0], 4 - gl.ROWS_VISIBLE + 1)  # scrolled to keep it in view
        app.browse_action("up")
        self.assertEqual(app.sel[0], 3 * gl.COLS)
        app.sel[0] = n - 2
        app.browse_action("right")
        app.browse_action("right")  # it wraps from the last game to the first
        self.assertEqual(app.sel[0], 0)
        self.assertEqual(app.first_row[0], 0)

    def test_down_into_a_shorter_last_row_goes_to_the_last_game(self):
        app = self.app
        games = list(app.config.games)
        n = 2 * gl.COLS + 2  # a last row of 2 under two full rows
        app.config.games = games[:n]
        try:
            app.sel[0] = 2 * gl.COLS - 1  # end of the row above the last
            app.browse_action("down")
            self.assertEqual(app.sel[0], n - 1)
        finally:
            app.config.games = games

    def test_carousel_uses_up_down_for_systems(self):
        app = self.app
        app.toggle_view()
        self.assertEqual(app.view, "carousel")
        app.browse_action("down")
        self.assertEqual(app.tab, 1)
        app.browse_action("up")
        self.assertEqual(app.tab, 0)
        app.toggle_view()
        self.assertEqual(app.view, "grid")


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "roms").mkdir()
        self.exe = self.tmp / "Supermodel.exe"
        self.exe.write_bytes(b"")
        self.emus = {"supermodel": {"name": "Supermodel", "exe": str(self.exe), "romdir": "roms",
                                    "check_rom": True, "args": ["{rom_file}", "-fullscreen"]}}

    def test_ready_when_exe_and_rom_exist(self):
        (self.tmp / "roms" / "scud.zip").write_bytes(b"")
        g = gl.Game(id="scud", title="Scud Race", system="model3", emulator="supermodel", rom="scud")
        p = gl.plan_launch(g, self.emus)
        self.assertTrue(p.ready, p.problem)
        self.assertEqual(p.cmd, [str(self.exe), str(self.tmp / "roms" / "scud.zip"), "-fullscreen"])
        self.assertEqual(p.cwd, self.tmp)

    def test_extra_args_follow_the_emulators(self):
        (self.tmp / "roms" / "scud.zip").write_bytes(b"")
        g = gl.Game(id="scud", title="Scud Race", system="model3", emulator="supermodel", rom="scud",
                    extra_args=["-ffb-scud-enhanced", "-game={rom}"])
        self.assertEqual(gl.plan_launch(g, self.emus).cmd[2:], ["-fullscreen", "-ffb-scud-enhanced", "-game=scud"])

    def test_missing_rom_and_missing_exe(self):
        g = gl.Game(id="eca", title="ECA", system="model3", emulator="supermodel", rom="eca")
        plan = gl.plan_launch(g, self.emus)
        self.assertIn("Missing eca.zip: put it in", plan.problem)
        self.assertEqual([n for n, _ in plan.missing], ["eca.zip"])
        self.emus["supermodel"]["exe"] = str(self.tmp / "nope.exe")
        self.assertIn("Supermodel not found", gl.plan_launch(g, self.emus).problem)

    def test_port_without_exe_offers_its_page(self):
        g = gl.Game(id="rush", title="Rush", system="pc", exe="", url="https://example.invalid/")
        p = gl.plan_launch(g, self.emus)
        self.assertFalse(p.ready)
        self.assertEqual(p.url, "https://example.invalid/")


def make_zip(path: Path, files: dict) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return path


class UpdaterTests(unittest.TestCase):
    def setUp(self):
        self.app = Path(tempfile.mkdtemp())
        self.emu = self.app / "Emulators" / "Emu"
        (self.emu / "Config").mkdir(parents=True)
        (self.emu / "emu.exe").write_bytes(b"old exe")
        (self.emu / "same.txt").write_bytes(b"same")
        (self.emu / "Config" / "emu.ini").write_bytes(b"[ Global ]\r\nVolume = 30\r\n")
        self.state = self.app / "updates.json"
        self.state.write_text(json.dumps({"emu": {"tag": "v1"}}), encoding="utf-8")
        self.src = {"id": "emu", "name": "Emu", "repo": "someone/emu", "asset": r"windows\.zip$",
                    "dir": "Emulators/Emu", "keep": ["Config/emu.ini"], "merge_ini": ["Config/emu.ini"],
                    "skip": ["*.cmd"]}
        self.zip = make_zip(self.app / "release.zip", {
            "emu-v2/emu.exe": b"new exe", "emu-v2/same.txt": b"same", "emu-v2/Run.cmd": b"x",
            "emu-v2/Config/new.xml": b"<games/>",
            "emu-v2/Config/emu.ini": "[ Global ]\nVolume = 100\nFFB = true\n\n; the new game\n[ scud ]\nDrift = 100\n"})
        self.fetched = []

    def releases(self, tag="v2"):
        return lambda url: [
            {"tag_name": "v3-beta", "prerelease": True, "assets": [{"name": "emu-windows.zip", "size": 1,
                                                                   "browser_download_url": "beta"}]},
            {"tag_name": tag, "prerelease": False, "assets": [
                {"name": "emu-linux.tar.gz", "size": 1, "browser_download_url": "linux"},
                {"name": "emu-windows.zip", "size": self.zip.stat().st_size, "browser_download_url": "win"}]}]

    def fetch(self, url, dest, size=0, progress=None):
        self.fetched.append(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(self.zip.read_bytes())

    def run_updates(self, tag="v2"):
        return updater.run_updates([self.src], self.app, self.state, get_json=self.releases(tag), fetch=self.fetch)

    def test_new_release_is_laid_over_the_folder(self):
        (r,) = self.run_updates()
        self.assertEqual(r.action, "updated", r.detail)
        self.assertEqual(self.fetched, ["win"])  # not the pre-release, not the Linux build
        self.assertEqual((self.emu / "emu.exe").read_bytes(), b"new exe")
        self.assertEqual((self.emu / "Config" / "new.xml").read_bytes(), b"<games/>")
        self.assertFalse((self.emu / "Run.cmd").exists())
        ini = (self.emu / "Config" / "emu.ini").read_bytes().decode()
        self.assertIn("Volume = 30", ini)  # yours kept
        self.assertNotIn("Volume = 100", ini)
        self.assertIn("FFB = true", ini)  # the new key, in its section
        self.assertLess(ini.index("FFB = true"), ini.index("[ scud ]"))
        self.assertIn("; the new game\r\n[ scud ]\r\nDrift = 100\r\n", ini)
        backup = self.app / "Updates" / "backup" / "emu" / "v1"
        self.assertEqual((backup / "emu.exe").read_bytes(), b"old exe")
        self.assertIn("Volume = 30", (backup / "Config" / "emu.ini").read_text())
        self.assertFalse((backup / "same.txt").exists())
        self.assertEqual(json.loads(self.state.read_text())["emu"]["tag"], "v2")
        self.assertFalse((self.app / "Updates" / "downloads" / "emu-windows.zip").exists())
        (again,) = self.run_updates()
        self.assertEqual(again.action, "current")
        self.assertEqual(self.fetched, ["win"])

    def test_failure_puts_back_what_was_changed(self):
        (self.emu / "same.txt").unlink()
        (self.emu / "same.txt").mkdir()  # a folder where the release has a file: copying it fails
        (r,) = self.run_updates()
        self.assertEqual(r.action, "failed")
        self.assertEqual((self.emu / "emu.exe").read_bytes(), b"old exe")
        self.assertFalse((self.emu / "Config" / "new.xml").exists())
        self.assertEqual(json.loads(self.state.read_text())["emu"]["tag"], "v1")

    def test_only_if_installed(self):
        self.src.update(dir="PC/Port", only_if_installed=True)
        (r,) = self.run_updates()
        self.assertEqual(r.action, "not installed")
        (self.app / "PC" / "Port").mkdir(parents=True)
        (self.app / "PC" / "Port" / "port.exe").write_bytes(b"x")
        self.state.write_text("{}", encoding="utf-8")
        (r,) = self.run_updates()
        self.assertEqual(r.action, "adopted")  # recorded, nothing downloaded
        self.assertEqual(self.fetched, [])
        (r,) = self.run_updates("v3")
        self.assertEqual(r.action, "updated")

    def test_offline_is_quiet(self):
        def offline(url):
            raise OSError("no network")
        (r,) = updater.run_updates([self.src], self.app, self.state, get_json=offline, fetch=self.fetch)
        self.assertEqual(r.action, "failed")
        self.assertIn("reach GitHub", r.detail)

    def test_merge_ini_without_news_changes_nothing(self):
        mine = "; mine\n[ A ]\nX = 1\n\n[ B ]\nY = 2\n"
        self.assertEqual(updater.merge_ini(mine, "[ A ]\nX = 5\n[ B ]\nY = 9\n"), mine)

    def test_shipped_update_sources_are_valid(self):
        cfg = gl.load_config()
        ids = [u["id"] for u in cfg.updates]
        self.assertEqual(len(ids), len(set(ids)))
        for u in cfg.updates:
            src = updater.Source.from_dict(u)
            self.assertRegex(src.repo, r"^[\w.-]+/[\w.-]+$")
            __import__("re").compile(src.asset)

    def test_ask_mode_reports_and_force_installs(self):
        self.src["mode"] = "ask"
        (r,) = self.run_updates()
        self.assertEqual((r.action, r.old_tag, r.new_tag), ("available", "v1", "v2"))
        self.assertEqual(self.fetched, [])
        self.assertEqual((self.emu / "emu.exe").read_bytes(), b"old exe")
        (r,) = updater.run_updates([self.src], self.app, self.state, get_json=self.releases(), fetch=self.fetch,
                                   force=True)
        self.assertEqual(r.action, "updated")
        self.assertEqual((self.emu / "emu.exe").read_bytes(), b"new exe")

    def test_fresh_install_copies_the_roms_in(self):
        rom = self.app / "ROMs" / "model3" / "scud.zip"
        rom.parent.mkdir(parents=True)
        rom.write_bytes(b"rom")
        self.src.update(dir="PC/Port", mode="ask", exe="emu.exe", needs=[{"from": "ROMs/model3/scud.zip", "to": "scud.zip"}])
        src = updater.Source.from_dict(self.src)
        state = {}
        r = updater.apply(src, updater.latest_release(src, self.releases()), self.app, state, fetch=self.fetch)
        self.assertEqual(r.action, "installed", r.detail)
        self.assertEqual((self.app / "PC" / "Port" / "scud.zip").read_bytes(), b"rom")
        self.assertEqual(state["emu"]["tag"], "v2")

    def test_a_copy_found_installed_is_dated_by_its_exe(self):
        import os
        port = self.app / "PC" / "Port"
        port.mkdir(parents=True)
        (port / "emu.exe").write_bytes(b"x")
        built = __import__("datetime").datetime(2026, 11, 7, 22, 0).timestamp()
        os.utime(port / "emu.exe", (built, built))
        self.src.update(dir="PC/Port", mode="ask", exe="emu.exe")
        self.state.write_text("{}", encoding="utf-8")
        rels = [{"tag_name": t, "published_at": d, "assets": [{"name": "emu-windows.zip", "size": 1,
                                                                 "browser_download_url": t}]}
                for t, d in (("0.0.17", "2026-11-30T01:00:00Z"), ("0.0.16", "2026-11-07T21:39:37Z"),
                             ("0.0.15", "2026-11-01T02:00:00Z"))]
        (r,) = updater.run_updates([self.src], self.app, self.state, get_json=lambda url: rels, fetch=self.fetch)
        self.assertEqual((r.action, r.old_tag, r.new_tag), ("available", "0.0.16", "0.0.17"))
        self.assertEqual(json.loads(self.state.read_text())["emu"]["tag"], "0.0.16")

    def test_the_exe_checksum_beats_the_date(self):
        import zlib
        exe = self.app / "port.exe"
        exe.write_bytes(b"build 17")
        now = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
        rels = [updater.Release(t, "p.zip", t, 10, (now - __import__("datetime").timedelta(hours=h)).isoformat())
                for t, h in (("0.0.17", 1), ("0.0.16", 3))]
        crcs = {"0.0.17": zlib.crc32(b"build 17"), "0.0.16": 1}
        self.assertEqual(updater.guess_installed(rels, exe, lambda r, name: crcs[r.tag]).tag, "0.0.17")
        self.assertEqual(updater.guess_installed(rels, exe, lambda r, name: None).tag, "0.0.16")  # by date

    def test_nicolauncher_compares_commits(self):
        game = self.app / "PC" / "Nico" / "projects" / "sr2"
        (game / "save" / "update").mkdir(parents=True)
        (game / "save" / "update" / "version.txt").write_text("abc1234def\nmore\n", encoding="utf-8")
        src = updater.Source.from_dict(dict(id="sr2", name="SR2", kind="nicolauncher", repo="a/b",
                                            dir="PC/Nico/projects/sr2", version_file="save/update/version.txt",
                                            launcher="PC/Nico/NicoLauncher.exe", mode="ask"))
        same = updater.check(src, self.app, {}, get_json=lambda url: {"sha": "abc1234def" + "0" * 30})
        self.assertEqual(same.action, "current")
        newer = updater.check(src, self.app, {}, get_json=lambda url: {"sha": "fff" + "0" * 37})
        self.assertEqual((newer.action, newer.old_tag, newer.new_tag), ("available", "abc1234", "fff0000"))
        started = []
        r = updater.apply(src, newer.release, self.app, {}, launch=lambda cmd, **kw: started.append(cmd))
        self.assertEqual(r.action, "failed")  # no NicoLauncher.exe
        (self.app / "PC" / "Nico" / "NicoLauncher.exe").write_bytes(b"")
        r = updater.apply(src, newer.release, self.app, {}, launch=lambda cmd, **kw: started.append(cmd))
        self.assertEqual(r.action, "started")
        self.assertTrue(started[0][0].endswith("NicoLauncher.exe"))


    def test_a_build_tool_with_a_json_record(self):
        d = self.app / "PC" / "S3"
        (d / ".super3dx").mkdir(parents=True)
        (d / ".super3dx" / "update.json").write_text(json.dumps({"commit": "8172c69abc"}), encoding="utf-8")
        src = updater.Source.from_dict(dict(id="s3", name="S3", kind="build", repo="a/b", dir="PC/S3",
                                            version_file=".super3dx/update.json", version_key="commit",
                                            launcher="PC/S3/setup.bat", mode="ask"))
        self.assertEqual(updater.check(src, self.app, {}, get_json=lambda u: {"sha": "8172c69abc" + "0" * 30}).action,
                         "current")
        self.assertEqual(updater.check(src, self.app, {}, get_json=lambda u: {"sha": "1" * 40}).action, "available")

    def test_a_web_page_source(self):
        d = self.app / "PC" / "R" / "share" / "doc"
        d.mkdir(parents=True)
        (d / "README.txt").write_text("Release 0.7.1 includes the following changes:", encoding="utf-8")
        (self.app / "PC" / "R" / "bin").mkdir()
        (self.app / "PC" / "R" / "bin" / "r.exe").write_bytes(b"")
        src = updater.Source.from_dict(dict(id="r", name="R", kind="web", repo="x/y", dir="PC/R", exe="bin/r.exe",
                                            page="https://example.invalid/", mode="ask",
                                            page_regex=r"r-(\d+\.\d+(?:\.\d+)?)-windows",
                                            version_file="share/doc/README.txt",
                                            version_regex=r"Release (\d+\.\d+(?:\.\d+)?) includes"))
        page = lambda new: (lambda url: f'<a href="/r-{new}-windows.exe"> <a href="/r-0.6.0-windows.exe">')
        self.assertEqual(updater.check(src, self.app, {}, get_text=page("0.7.1")).action, "current")
        r = updater.check(src, self.app, {}, get_text=page("0.10.0"))
        self.assertEqual((r.action, r.old_tag, r.new_tag), ("available", "0.7.1", "0.10.0"))
        opened = []
        self.assertEqual(updater.apply(src, r.release, self.app, {}, opener=opened.append).action, "started")
        self.assertEqual(opened, ["https://example.invalid/"])


class ModsTests(unittest.TestCase):
    REL = "https://api.github.com/repos/a/game/releases/latest"

    def setUp(self):
        self.app = Path(tempfile.mkdtemp())
        self.game = self.app / "PC" / "Game"
        (self.game / "Mods" / "Maps" / "ENNA").mkdir(parents=True)
        (self.game / "Mods" / "Maps" / "ENNA" / "course.id").write_text("old")
        (self.game / "data").mkdir()
        (self.game / "data" / "version.txt").write_text("0.3.95-community-replays.68\n")
        (self.game / "game.exe").write_bytes(b"")
        self.src = updater.Source.from_dict(dict(
            id="g", name="Game", repo="a/game", dir="PC/Game", mode="ask", exe="game.exe", only_if_installed=True,
            asset=r"-Windows-x64\.zip$", version_file="data/version.txt", self_update="Choose Update in the game",
            mods={"dir": "Mods/Maps", "asset": r"^Track-(.+)\.zip$", "gamebanana": 7}))
        self.sums = "aaa  Track-ENNA.zip\nbbb  Track-HAKONE.zip\n"

    def get_json(self, url):
        if url == self.REL:
            return {"assets": [{"name": n, "browser_download_url": "rel/" + n, "size": 10}
                               for n in ("Track-ENNA.zip", "Track-HAKONE.zip", "SHA256SUMS.txt")]}
        if "/Mod/Index" in url:
            return {"_aRecords": [{"_idRow": 1, "_sModelName": "Mod", "_sName": "Enna (GB)"},
                                  {"_idRow": 2, "_sModelName": "Mod", "_sName": "Akina Snow"}]}
        if "/Mod/1/" in url:
            return {"_aFiles": [{"_idRow": 11, "_sFile": "enna.zip", "_nFilesize": 5, "_sDownloadUrl": "gb/11"}]}
        if "/Mod/2/" in url:
            return {"_aFiles": [{"_idRow": 21, "_sFile": "akina.zip", "_nFilesize": 5, "_sDownloadUrl": "gb/21",
                                 "_sMd5Checksum": "m1"}]}
        if "/releases" in url:
            return [{"tag_name": "v0.3.95-community-replays.69", "assets": [
                {"name": "G-0.3.95.69-Windows-x64.zip", "browser_download_url": "x", "size": 1}]}]
        raise AssertionError(url)

    def listing(self, url, size):
        self.listed.append(url)
        return {"gb/11": ["Mods/Maps/ENNA/course.id"], "gb/21": ["Mods/Maps/AKINA_SNOW/course.id",
                                                                 "Mods/Maps/AKINA_SNOW/road.bin"]}[url]

    def check(self, state):
        self.listed = []
        return mods.check(self.src, self.app, state, self.get_json, lambda url: self.sums, self.listing)

    def test_finds_new_mods_and_adopts_what_is_there(self):
        state = {}
        st = self.check(state)
        self.assertEqual(st.installed, ["ENNA"])
        self.assertEqual([(m.folder, m.origin) for m in st.new], [("AKINA_SNOW", "gamebanana"), ("HAKONE", "release")])
        self.assertEqual(state["mods:g"]["installed"]["ENNA"]["ver"], "aaa")  # the release's, not GameBanana's
        self.assertEqual(self.check(state).updates, [])
        self.assertEqual(self.listed, [])  # GameBanana zips are listed once
        self.sums = "ccc  Track-ENNA.zip\n"
        self.assertEqual([m.folder for m in self.check(state).updates], ["ENNA"])
        real = self.get_json
        self.get_json = lambda url: (_ for _ in ()).throw(OSError("403")) if url == self.REL else real(url)
        st = self.check(state)  # GitHub refuses: GameBanana's ENNA is not taken for an update of the release's
        self.assertEqual((st.updates, bool(st.failed)), ([], True))

    def test_installs_from_either_layout(self):
        state = {}
        st = self.check(state)

        def fetch(url, dest, size, progress):
            dest.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(dest, "w") as z:
                if url == "gb/21":
                    z.writestr("Mods/Maps/AKINA_SNOW/course.id", "12")
                else:
                    z.writestr("HAKONE/course.id", "13")

        for m in st.new:
            mods.install(m, self.src, self.app, state, fetch=fetch)
        maps = self.game / "Mods" / "Maps"
        self.assertEqual(sorted(p.name for p in maps.iterdir()), ["AKINA_SNOW", "ENNA", "HAKONE"])
        self.assertEqual((maps / "AKINA_SNOW" / "course.id").read_text(), "12")
        self.assertEqual(self.check(state).new, [])
        self.sums = "ccc  Track-ENNA.zip\nbbb  Track-HAKONE.zip\n"
        enna = self.check(state).updates[0]
        mods.install(enna, self.src, self.app, state,
                     fetch=lambda url, dest, size, progress: zipfile.ZipFile(dest, "w").writestr("ENNA/course.id", "new"))
        self.assertEqual((maps / "ENNA" / "course.id").read_text(), "new")
        self.assertEqual(self.check(state).updates, [])

    def test_game_version_from_its_file_and_updated_in_the_game(self):
        r = updater.check(self.src, self.app, {}, get_json=self.get_json)
        self.assertEqual((r.action, r.old_tag), ("available", "0.3.95-community-replays.68"))
        started = []
        r = updater.apply(self.src, r.release, self.app, {}, launch=lambda cmd, cwd: started.append(cmd))
        self.assertEqual((r.action, r.detail), ("started", "Choose Update in the game"))
        self.assertEqual(started, [[str(self.game / "game.exe")]])
        (self.game / "data" / "version.txt").write_text("0.3.95-community-replays.69")
        self.assertEqual(updater.check(self.src, self.app, {}, get_json=self.get_json).action, "current")


class PortRomTests(unittest.TestCase):
    """A port's own ROM files, as its project lists them."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "Port" / "roms").mkdir(parents=True)
        (self.root / "Port" / "game.exe").write_bytes(b"")
        self.patch = mock.patch.object(gl, "APP_DIR", self.root)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def game(self, roms):
        return gl.Game(id="g", title="G", system="pc", exe="Port/game.exe", url="https://example.org", roms=roms)

    def test_names_what_is_missing_and_where_it_goes(self):
        (self.root / "Port" / "roms" / "raverace.zip").write_bytes(b"")
        plan = gl.plan_launch(self.game([{"file": "roms/raverace.zip", "what": "Rave Racer"},
                                         {"file": "roms/namcoc74.zip", "what": "the C74 program"},
                                         {"file": "roms/extra.zip", "what": "adds a track", "optional": True}]),
                              {})
        self.assertFalse(plan.ready)
        self.assertEqual(plan.missing, [("namcoc74.zip", "the C74 program")])
        self.assertEqual(plan.problem, "Missing namcoc74.zip: put it in Port/roms")
        self.assertEqual(plan.optional, [("extra.zip", "adds a track")])

    def test_either_file_will_do_and_optional_ones_do_not_stop_it(self):
        (self.root / "Port" / "roms" / "b.chd").write_bytes(b"")
        plan = gl.plan_launch(self.game([{"file": "roms/a.chd|roms/b.chd", "what": "the disc"},
                                         {"file": "roms/extra.zip", "what": "adds a track", "optional": True},
                                         {"what": "asked for by its own setup", "check": False}]), {})
        self.assertTrue(plan.ready)
        self.assertEqual(plan.optional, [("extra.zip", "adds a track")])
        both = gl.plan_launch(self.game([{"file": "roms/x.chd|roms/y.chd", "what": "the disc"}]), {})
        self.assertEqual(both.missing, [("x.chd or y.chd", "the disc")])

    def test_a_port_not_installed_says_what_it_will_need(self):
        g = replace(self.game([{"what": "your srally2.zip", "check": False}]), exe="Port/missing.exe")
        self.assertEqual(gl.plan_launch(g, {}).needs, ["your srally2.zip"])


class CaptureStopTests(unittest.TestCase):
    """Capture title screens with a pretend game: it can always be stopped, and nothing waits on the game."""

    @classmethod
    def setUpClass(cls):
        gl.pygame.init()

    def setUp(self):
        self.app = gl.App(headless=True)
        self.app.headless = False  # as on the real screen, but no window is touched
        self.app.set_window_visible = lambda v: None
        self.games = self.app.config.games[:2]
        for g in self.games:  # as if installed
            self.app.plans[g.id] = mock.Mock(ready=True)
        self.esc, self.killed, self.procs, self.shot = False, [], [], None
        self.grab_waits = None
        test = self

        def popen(cmd, cwd=None):
            p = FakeProc()
            test.procs.append(p)
            return p

        def grab(pid):
            if test.grab_waits:
                test.grab_waits.wait(5)
            return test.shot

        def kill(pid):
            test.killed.append(pid)
            for p in test.procs:
                p.code = 1

        patches = [mock.patch.object(gl.artwork, "key_down", lambda vk: test.esc),
                   mock.patch.object(gl.artwork, "kill_tree_async", kill),
                   mock.patch.object(gl.artwork, "capture_process", grab),
                   mock.patch.object(gl.subprocess, "Popen", popen),
                   mock.patch.object(gl, "prepare_launch", lambda plan: None),
                   mock.patch.object(gl.os, "name", "nt")]
        for pt in patches:
            pt.start()
            self.addCleanup(pt.stop)
        self.app.config.settings["capture_seconds"] = 5
        self.app.start_capture(self.games)
        self.assertEqual(self.app.state, "capture")

    def run_for(self, seconds, actions=()):
        for _ in range(int(seconds * 10)):
            if self.app.state != "capture":
                return
            self.app.update_capture(0.1, list(actions))

    def test_esc_stops_while_a_game_is_in_front(self):
        self.run_for(4)  # the gap, then the first game starts
        self.assertEqual(len(self.procs), 1)
        self.esc = True
        self.run_for(1)
        self.assertEqual(self.killed, [4242])
        self.assertEqual(self.app.state, "browse")
        self.assertEqual(len(self.procs), 1)  # the second game never started

    def test_esc_held_from_before_does_not_stop_it(self):
        self.esc = True
        self.app.capture["esc"] = True
        self.run_for(4)
        self.assertEqual(self.app.state, "capture")

    def test_the_menu_button_stops_it_between_games(self):
        self.run_for(1, ["back"])
        self.assertEqual((self.app.state, self.procs), ("browse", []))

    def test_a_window_that_does_not_answer_is_closed_and_the_run_goes_on(self):
        self.grab_waits = threading.Event()  # the grab hangs
        self.run_for(3 + 5 + 1)
        self.assertEqual(self.app.capture["phase"], "grab")
        self.run_for(gl.App.CAPTURE_GRAB_LIMIT + 1)
        self.assertEqual(self.killed, [4242])  # closed, and the launcher kept going meanwhile
        self.run_for(4)
        self.assertEqual(len(self.procs), 2)  # on to the next game
        self.grab_waits.set()

    def test_a_picture_is_saved(self):
        self.shot = (64, 64, bytes([200]) * (64 * 64 * 4))
        saved = []
        self.app.save_capture = lambda g, shot: saved.append(g.id)
        self.run_for(30)
        self.assertEqual(saved, [g.id for g in self.games])
        self.assertEqual(self.app.state, "browse")


class ArtworkTests(unittest.TestCase):
    def setUp(self):
        self.art = Path(tempfile.mkdtemp())

    def test_your_own_picture_then_captured_then_libretro(self):
        self.assertIsNone(artwork.find_art(self.art, "scud"))
        (self.art / "libretro").mkdir()
        (self.art / "libretro" / "scud.png").write_bytes(b"x")
        self.assertEqual(artwork.find_art(self.art, "scud").parent.name, "libretro")
        (self.art / "captured").mkdir()
        (self.art / "captured" / "scud.png").write_bytes(b"x")
        self.assertEqual(artwork.find_art(self.art, "scud").parent.name, "captured")
        (self.art / "scud.jpg").write_bytes(b"x")
        self.assertEqual(artwork.find_art(self.art, "scud"), self.art / "scud.jpg")
        # the Menu's Pictures choice
        self.assertIsNone(artwork.find_art(self.art, "scud", "titles"))
        self.assertEqual(artwork.find_art(self.art, "scud", "downloaded").parent.name, "libretro")
        self.assertEqual(artwork.find_art(self.art, "scud", "captured").parent.name, "captured")
        self.assertIsNone(artwork.find_art(self.art, "daytona", "captured"))  # none of that kind: its title card

    def test_libretro_tries_titles_then_snaps_then_flyers(self):
        asked = []

        def fetch(url):
            asked.append(url)
            return artwork.PNG + b"snap" if "Named_Snaps" in url else None

        out = artwork.download_libretro(self.art, "cruisn", ["MAME/Cruis'n USA (rev L4.1)"], fetch)
        self.assertEqual(out.read_bytes(), artwork.PNG + b"snap")
        self.assertEqual(asked[0], "https://raw.githubusercontent.com/libretro-thumbnails/MAME/master/Named_Titles/"
                                   "Cruis%27n%20USA%20%28rev%20L4.1%29.png")
        self.assertEqual(len(asked), 2)
        self.assertIsNone(artwork.download_libretro(self.art, "x", ["MAME/Nothing"], lambda url: None))

    def test_black_screens_are_not_kept(self):
        self.assertTrue(artwork.mostly_black(bytes(4 * 640 * 480)))
        self.assertFalse(artwork.mostly_black(bytes([200, 120, 40, 255]) * (640 * 480)))


if __name__ == "__main__":
    sys.exit(unittest.main())
