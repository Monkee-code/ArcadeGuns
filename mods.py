"""Optional add-ons for a port, each a folder of its own (Initial D 3 Reimagined's course packs in Mods/Maps).

They come from two places, as the port's README links them:

- its GitHub release: files matching "asset", whose first group is the folder (Initial-D-Track-ENNA.zip -> ENNA).
  The release's SHA256SUMS.txt, when there is one, tells when a pack has changed.
- GameBanana: every mod of the game ("gamebanana", its game id). The folder is read from the zip's own listing
  (a few HTTP range requests, remembered afterwards), whatever prefix it is packed with (Mods/Maps/ENNA/...).

The same folder from both places is the release's. A mod is installed by downloading its zip and putting its folder
in place of the old one (the old one is kept until the new one is complete). What was installed, and from which
file, is kept in updates.json under "mods:<source id>". Folders already there with no record are counted as
installed and up to date.
"""
from __future__ import annotations

import json
import re
import shutil
import time
import urllib.parse
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import updater

GB_API = "https://gamebanana.com/apiv11"


@dataclass
class Mod:
    folder: str
    name: str
    url: str
    size: int
    origin: str  # "release" or "gamebanana"
    ver: str  # the file's checksum (or GameBanana file), to tell when it changes
    page: str = ""


@dataclass
class Status:
    installed: list = field(default_factory=list)  # folder names
    new: list = field(default_factory=list)  # Mod
    updates: list = field(default_factory=list)  # Mod
    failed: str = ""

    def summary(self) -> str:
        bits = [f"{len(self.installed)} installed"]
        if self.new:
            bits.append(f"{len(self.new)} new")
        if self.updates:
            bits.append(f"{len(self.updates)} updated")
        return ", ".join(bits)


def mods_dir(src: updater.Source, app_dir: Path) -> Path:
    return updater.target_of(src, app_dir) / src.mods.get("dir", "Mods")


def installed_folders(src: updater.Source, app_dir: Path) -> list:
    d = mods_dir(src, app_dir)
    return sorted(p.name for p in d.iterdir() if p.is_dir()) if d.is_dir() else []


def _prefixes(src: updater.Source) -> list:
    """The leading paths a zip may pack its folder under: the tails of the mods folder ("Mods/Maps/", "Maps/")."""
    parts = Path(src.mods.get("dir", "Mods")).as_posix().strip("/").split("/")
    return ["/".join(parts[i:]) + "/" for i in range(len(parts))]


def folder_in(names: list, src: updater.Source) -> str | None:
    """The one folder a mod's zip holds, below any of the prefixes."""
    tops = set()
    for n in names:
        n = n.replace("\\", "/").lstrip("/")
        for p in _prefixes(src):
            if n.lower().startswith(p.lower()):
                n = n[len(p):]
                break
        if "/" in n:
            tops.add(n.split("/", 1)[0])
    return tops.pop() if len(tops) == 1 else None


def _remote_names(url: str, size: int) -> list:
    return zipfile.ZipFile(updater._RemoteFile(url, size)).namelist()


def from_release(src: updater.Source, get_json, get_text) -> list:
    pattern = re.compile(src.mods["asset"])
    try:
        rel = get_json(updater.API.format(repo=src.repo) + "/releases/latest")
    except OSError as e:
        raise updater.UpdateError(f"couldn't reach GitHub: {e}") from e
    assets = rel.get("assets", [])
    sums = {}
    for a in assets:
        if a["name"].upper().startswith("SHA256SUMS"):
            try:
                for line in get_text(a["browser_download_url"]).splitlines():
                    bits = line.split()
                    if len(bits) == 2:
                        sums[bits[1].lstrip("*")] = bits[0]
            except OSError:
                pass
    out = []
    for a in assets:
        m = pattern.search(a["name"])
        if m:
            out.append(Mod(m.group(1), a["name"], a["browser_download_url"], int(a.get("size", 0)), "release",
                           sums.get(a["name"]) or f"size {a.get('size', 0)}",
                           f"https://github.com/{src.repo}/releases/latest"))
    return out


def from_gamebanana(src: updater.Source, get_json, known: dict, list_zip=_remote_names) -> list:
    """known: GameBanana file id -> folder, from earlier checks (filled in here)."""
    game = src.mods.get("gamebanana")
    if not game:
        return []
    q = urllib.parse.urlencode({"_nPerpage": 50, "_aFilters[Generic_Game]": game})
    try:
        index = get_json(f"{GB_API}/Mod/Index?{q}")
    except OSError as e:
        raise updater.UpdateError(f"couldn't reach GameBanana: {e}") from e
    out = []
    for rec in index.get("_aRecords", []):
        if rec.get("_sModelName") != "Mod" or not rec.get("_bHasFiles", True):
            continue
        try:
            files = get_json(f"{GB_API}/Mod/{rec['_idRow']}/DownloadPage").get("_aFiles", [])
        except OSError:
            continue
        zips = [f for f in files if str(f.get("_sFile", "")).lower().endswith(".zip")]
        if not zips:
            continue
        f = max(zips, key=lambda f: f.get("_tsDateAdded", 0))  # its newest file
        fid = str(f.get("_idRow") or f["_sDownloadUrl"].rstrip("/").rsplit("/", 1)[-1])
        if fid not in known:
            try:
                known[fid] = folder_in(list_zip(f["_sDownloadUrl"], int(f["_nFilesize"])), src)
            except (OSError, zipfile.BadZipFile, ValueError):
                continue  # try again next time
        if known[fid]:
            out.append(Mod(known[fid], rec.get("_sName", f["_sFile"]), f["_sDownloadUrl"], int(f["_nFilesize"]),
                           "gamebanana", f.get("_sMd5Checksum") or f"file {fid}",
                           f"https://gamebanana.com/mods/{rec['_idRow']}"))
    return out


def check(src: updater.Source, app_dir: Path, state: dict, get_json=updater._get_json,
          get_text=updater._get_text, list_zip=_remote_names) -> Status:
    rec = state.setdefault(f"mods:{src.id}", {})
    have = installed_folders(src, app_dir)
    st = Status(installed=have)
    try:
        found = from_release(src, get_json, get_text) if src.mods.get("asset") else []
    except updater.UpdateError as e:
        found, st.failed = [], str(e)
    try:
        found += from_gamebanana(src, get_json, rec.setdefault("gamebanana_folders", {}), list_zip)
    except updater.UpdateError as e:
        st.failed = st.failed or str(e)
    chosen = {}
    for m in found:  # the release's copy first: the same folder from GameBanana is left out
        chosen.setdefault(m.folder.lower(), m)
    lower = {h.lower(): h for h in have}
    done = rec.setdefault("installed", {})
    for key, m in sorted(chosen.items()):
        if key not in lower:
            st.new.append(m)
        elif lower[key] not in done:
            done[lower[key]] = {"origin": m.origin, "ver": m.ver, "since": time.strftime("%Y-%m-%d %H:%M"),
                                "note": "found installed"}
        elif done[lower[key]].get("origin", m.origin) == m.origin and done[lower[key]].get("ver") != m.ver:
            st.updates.append(m)  # only against where it came from: GameBanana's copy of a release pack isn't newer
    return st


def install(mod: Mod, src: updater.Source, app_dir: Path, state: dict, status=lambda msg, frac=None: None,
            fetch=None) -> str:
    """Puts mod's folder in place; returns what happened (raises UpdateError)."""
    fetch = fetch or updater.download
    work = app_dir / "Updates"
    zip_path = work / "downloads" / f"{src.id}-{mod.folder}.zip"
    staging = work / "staging" / f"{src.id}-{mod.folder}"
    dest_root = mods_dir(src, app_dir)
    dest = dest_root / mod.folder
    old = dest_root / f".{mod.folder}.old"
    try:
        status(f"Downloading {mod.name}", 0.0)
        fetch(mod.url, zip_path, mod.size, lambda frac: status(f"Downloading {mod.name}", frac))
        status(f"Installing {mod.name}", None)
        root = updater.extract(zip_path, staging, False)
        for p in _prefixes(src):
            if (root / p).is_dir():
                root = root / p
                break
        got = [p for p in root.iterdir() if p.is_dir()]
        match = [p for p in got if p.name.lower() == mod.folder.lower()]
        if not match:
            raise updater.UpdateError(f"{mod.name} has no {mod.folder} folder")
        dest_root.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(old, ignore_errors=True)
        was_there = dest.exists()
        if was_there:
            dest.rename(old)
        try:
            shutil.move(str(match[0]), str(dest))
        except OSError:
            if old.exists():
                shutil.rmtree(dest, ignore_errors=True)
                old.rename(dest)
            raise
        shutil.rmtree(old, ignore_errors=True)
    except (OSError, zipfile.BadZipFile) as e:
        raise updater.UpdateError(f"{mod.name}: {e}") from e
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        zip_path.unlink(missing_ok=True)
    state.setdefault(f"mods:{src.id}", {}).setdefault("installed", {})[mod.folder] = {
        "origin": mod.origin, "ver": mod.ver, "since": time.strftime("%Y-%m-%d %H:%M")}
    return f"{'updated' if was_there else 'installed'} {mod.name} ({mod.folder})"


def to_json(st: Status) -> str:
    return json.dumps({"installed": st.installed, "new": [m.folder for m in st.new],
                       "updates": [m.folder for m in st.updates], "failed": st.failed})
