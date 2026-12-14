# ArcadeGuns

One fullscreen menu for light-gun games, driven entirely from the gun: point at a card and shoot to start it, shoot
off-screen to go back, and hold two buttons to quit a running game. Made for one or two
[GUN4IR](https://www.gun4ir.com/) guns; any gun that works as an absolute mouse can point and shoot too.

The launcher starts emulators and PC ports; it contains no games, ROMs, BIOS files or emulators.

## Quick start on Windows x64

1. Download the Windows ZIP from [Releases](https://github.com/Monkee-code/ArcadeGuns/releases) and extract the whole folder somewhere writable. Keep `ArcadeGuns.exe`, `_internal` and `launcher.json` together. Python is included.
2. Run `ArcadeGuns.exe`. Use a mouse or controller to browse before connecting a gun. The Steam tab can start installed games and open store pages.
3. For other games, supply your own emulators, PC ports, BIOS files and dumps. The included catalog shows the expected relative paths. Run `ArcadeGuns.exe --list` to write `launcher-output.txt` with the status of each game and version.
4. Use dedicated portable copies under this folder. ArcadeGuns writes settings into emulator and port folders. Back up your edited `launcher.json` before updating.
5. Close the GUN4IR GUI and use **Menu > Set up guns** and **Gun check**. Some games also require their own calibration.

The download contains no game artwork, shaders or ReShade. CRT-Royale requires the corresponding shader files and, where applicable, ReShade. Hardware testing with GUN4IR is still pending. Controller navigation and the quit combination were tested with an Xbox Elite Series 2.

## With the gun

| Do this | In the menu | In a game |
| --- | --- | --- |
| Trigger | start the game you point at, or press a button | shoot |
| Shoot off-screen, or A | back / open the menu | reload, in most games |
| B | next system | coin and start |
| Pedal | same as A | take cover, gas, grenade: the details under each game say |
| Hold A + B for 1.5 seconds | | quit to the menu |

**Set up guns** in the menu asks who is player 1 and player 2, and which buttons quit a game. Without it, GUN4IR guns go by
the player number in their firmware. **Gun check** shows where each gun points, with targets for 16:9 and 4:3, and
fires the recoil and the rumble.

## What it does before each game

- It tells the emulator which gun is player 1 and which is player 2. Every emulator numbers them differently and
  Windows reorders them after a replug, so this is written again each time (`emusetup.py`).
- It changes a gun's mode only where the game needs it, over the gun's serial port, and puts it back afterwards:
  4:3 for MAME, off-screen as a button for Supermodel. Nothing is saved in the gun.
- It passes on the game's own recoil signal where there is one (MAME's outputs, the namco22 ports, the House of the
  Dead III, Virtua Cop 2 and Vampire Night ports). Until that signal
  comes, and in every other game, the gun kicks on each trigger pull as usual.
- It puts CRT-Royale over games from the CRT era, always flat, because a curved picture would put every shot off.
  **Menu > CRT filter** turns it off and on for every game; it counts from the next start. Wii games go without, and
  so do the ports that draw with Vulkan (Virtua Cop 2, the Crisis Launcher games): ReShade needs an install there.
- In games that take coins only from the keyboard, B presses that key, only while the game is in front.

## A controller beside the gun

Guns often have no D-pad or Start button, and some games ask a yes/no question or need a direction. An Xbox-type
controller works next to the guns in every emulator: D-pad, A, B, Start and Select (Back). Switch it on before starting
the game.

In the launcher the controller moves through the menu with its D-pad or left stick (A selects, B goes back, LB and RB
change the tab), and holding **View + Menu** on one controller (Back + Start) quits a running game, like the gun's quit buttons.

Close the GUN4IR GUI first: only one program can use the gun's serial port.

## One or two guns

| Emulator | Guns | Recoil |
| --- | --- | --- |
| MAME | 2 | the game's signal where it has one |
| Supermodel, Flycast, RetroArch, DuckStation | 2 | on each shot |
| PCSX2, Dolphin | 1 (they read one pointer only) | on each shot |
| namco22 ports | 1 | Time Crisis II and Crisis Zone: the game's signal |
| PC ports | 1 or 2, by port: the details say | the game's signal in House of the Dead III, Virtua Cop 2 and Vampire Night |

A game with a PC port keeps its emulator as the version that starts; **Menu > Version** picks the port
(House of the Dead III and Vampire Night start their port). See `launcher.json` for the port paths.

## Steam

The **Steam** tab holds light-gun games sold on Steam. One that isn't on this PC opens its Steam page when you shoot
it; one Steam has installed starts through Steam, and the launcher comes back when the game closes. Nothing is bought,
installed or changed in Steam. Close an existing game before starting it here. The quit combo only stops
programs Steam tracked for this launch inside the game folder. If tracking is unavailable, quit the game in Steam. **Menu > Download pictures** fetches Steam banners.

## Example layout after setup

```
ArcadeGuns\
  ArcadeGuns.exe, _internal\   the launcher
  launcher.json                games, emulators, versions
  bindings.json, state.json    your guns, and where you were
  art\                         card pictures
  Emulators\  PC\  ROMs\  BIOS\
```

Every path in `launcher.json` is relative, so the folder works from any drive. Disc and cartridge games are found by
title: `Time Crisis (USA).chd` in `ROMs\psx` is enough.

## From the source

`run.cmd` sets up Python's packages and starts it, `build.cmd` builds the exe.

- `ArcadeGuns.exe --windowed` runs it in a window, `--list` prints each game's status and command.
- `python -m unittest test_launcher` runs the tests: no gun needed.
- `python gun_launcher.py --screenshots <folder>` draws every screen to a picture.
- `ARCADEGUNS_DIR` says which folder to use when running from source.

## Licence

MIT, see [LICENSE](LICENSE). The emulators and ports keep their own licences, and so do
[ReShade](https://reshade.me) (BSD) and its [CRT-Royale](https://github.com/akgunter/crt-royale-reshade) (GPL-2), which go in
`Emulators\ReShade` and are not part of this source.
