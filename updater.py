"""Installs and updates the emulators and ports listed in launcher.json's "updates".

Three kinds of source:

- "release" (the default): a GitHub release's zip, laid over a folder.
    - Files matching "keep" are never overwritten once they exist (your settings, saves, ROMs). Those also listed
      in "merge_ini" get the release's new sections and keys added, your values left as they are.
    - Files matching "skip" are not copied.
    - Every file replaced is first copied to Updates/backup/<source>/<old tag>/. If anything fails half way, the
      files already copied are put back, so a folder is never left half updated.
    - The release a folder is on is kept in updates.json. A folder found installed with no record is matched to a
      release by its "exe" file's date (builds are made just before they are published).
- "build" (or "nicolauncher"): a game its own tool builds from source (Sega Rally 2 Native by NicoLauncher, Super3DX+
  by its setup.bat). The commit it was built from is in a file of its own ("version_file", first word, or the
  "version_key" of a JSON file) and is compared with GitHub's latest; installing or updating runs that tool
  ("launcher"), which does the build.
- "web": a game published on a web page rather than GitHub (ProjectR). The page's first version ("page_regex") is
  compared with the one in a file of the installed copy ("version_file" + "version_regex"); Update opens the page.
- A "release" source with a "version_file" reads the version it is on from that file (Initial D 3 Reimagined's
  package-version.txt) instead of updates.json. With "self_update", the game updates itself: Update starts it
  ("exe") and says how.
- "git": a project built from a git clone (the Daytona USA recomp). Installing or updating runs git and the
  project's own setup script in a window of their own.

"mode": "auto" updates are installed at start without asking (the emulators); "ask" ones are only reported, and
the launcher's Menu installs them when you say so (the ports).
"""
from __future__ import annotations

import fnmatch
import io
import json
import os
import re
import shutil
import subprocess
import time
import urllib.parse
import urllib.request
import zipfile
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

API = "https://api.github.com/repos/{repo}"
USER_AGENT = "ArcadeGuns-updater"
TIMEOUT = 10


@dataclass
class Source:
    id: str
    name: str
    repo: str
    dir: str
    kind: str = "release"  # "release", "build" (alias "nicolauncher"), "git" or "web"
    mode: str = "auto"  # "auto": install at start; "ask": report, install from the Menu
    asset: str = r"(?i)win.*\.zip$"
    exe: str | None = None  # relative to dir: tells it is installed, and dates a folder with no record
    keep: list = field(default_factory=list)
    skip: list = field(default_factory=list)
    merge_ini: list = field(default_factory=list)
    strip_top_folder: bool | None = None  # None: strip it when the zip holds one folder and nothing else
    only_if_installed: bool = False
    prerelease: bool = False
    enabled: bool = True
    needs: list = field(default_factory=list)  # [{"from": "ROMs/model3/scud.zip", "to": "scud.zip"}] after installing
    branch: str = "main"  # git, nicolauncher
    version_file: str | None = None  # nicolauncher: relative to dir, the commit on its first line
    version_key: str | None = None  # build: the key holding the commit, when version_file is JSON
    launcher: str | None = None  # build: the tool that builds it (NicoLauncher.exe, setup.bat), relative to ArcadeGuns
    page: str | None = None  # web: the download page
    page_regex: str | None = None  # web: a regex whose first group is a version, first match = the latest
    version_regex: str | None = None  # web: a regex whose first group is the installed version, in version_file
    setup: list = field(default_factory=list)  # git: the command run in the clone after cloning or pulling
    self_update: str | None = None  # release: the game updates itself; Update starts "exe" and shows this hint
    mods: dict | None = None  # optional add-on folders, see mods.py: {"dir", "asset", "gamebanana"}

    @classmethod
    def from_dict(cls, d: dict) -> "Source":
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in d.items() if k in known})


@dataclass
class Release:
    tag: str
    asset: str = ""
    url: str = ""
    size: int = 0
    published: str = ""


@dataclass
class Result:
    source: Source
    # "updated", "installed", "current", "adopted", "available", "not installed", "failed", "disabled", "started"
    action: str
    detail: str = ""
    old_tag: str | None = None
    new_tag: str | None = None
    release: Release | None = None


class UpdateError(Exception):
    pass


# ---------------------------------------------------------------------------
# GitHub


def _get_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.loads(r.read().decode("utf-8"))


def releases(src: Source, get_json=_get_json) -> list:
    """The releases with a file matching src.asset, newest first (pre-releases only if src.prerelease)."""
    try:
        data = get_json(API.format(repo=src.repo) + "/releases?per_page=10")
    except OSError as e:
        raise UpdateError(f"couldn't reach GitHub: {e}") from e
    pattern = re.compile(src.asset)
    out = []
    for rel in data:
        if rel.get("draft") or (rel.get("prerelease") and not src.prerelease):
            continue
        for a in rel.get("assets", []):
            if pattern.search(a["name"]):
                out.append(Release(rel["tag_name"], a["name"], a["browser_download_url"], int(a.get("size", 0)),
                                   rel.get("published_at") or ""))
                break
    if not out:
        raise UpdateError(f"no release of {src.repo} has a file matching {src.asset!r}")
    return out


def latest_release(src: Source, get_json=_get_json) -> Release:
    return releases(src, get_json)[0]


def latest_commit(src: Source, get_json=_get_json) -> str:
    try:
        return get_json(API.format(repo=src.repo) + f"/commits/{urllib.parse.quote(src.branch)}")["sha"]
    except OSError as e:
        raise UpdateError(f"couldn't reach GitHub: {e}") from e
    except (KeyError, TypeError) as e:
        raise UpdateError(f"no commit for {src.repo} {src.branch}") from e


def _when(stamp: str) -> datetime | None:
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None


class _RemoteFile(io.RawIOBase):
    """A release file read in pieces (HTTP ranges): enough for zipfile to list it without downloading it."""

    def __init__(self, url: str, size: int):
        self.url, self.size, self.pos = url, size, 0

    def seekable(self):
        return True

    def readable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, offset, whence=0):
        self.pos = {0: offset, 1: self.pos + offset, 2: self.size + offset}[whence]
        return self.pos

    def read(self, n=-1):
        end = self.size if n is None or n < 0 else min(self.size, self.pos + n)
        if end <= self.pos:
            return b""
        req = urllib.request.Request(self.url, headers={"User-Agent": USER_AGENT,
                                                        "Range": f"bytes={self.pos}-{end - 1}"})
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            data = r.read()
            if r.status != 206:  # no ranges: the whole file came back
                data = data[self.pos:end]
        self.pos += len(data)
        return data


def _crc(path: Path) -> int:
    crc = 0
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            crc = zlib.crc32(chunk, crc)
    return crc


def release_crc(rel: Release, name: str) -> int | None:
    """The CRC of file `name` (matched on its last path part) in a release zip, read from the zip's directory."""
    try:
        with zipfile.ZipFile(_RemoteFile(rel.url, rel.size)) as z:
            for info in z.infolist():
                if info.filename.replace("\\", "/").rsplit("/", 1)[-1].lower() == name.lower():
                    return info.CRC
    except (OSError, zipfile.BadZipFile, ValueError):
        return None
    return None


def guess_installed(rels: list, exe: Path, crc_of=release_crc) -> Release:
    """The release a folder with no record holds. The releases published around the time its exe was built
    are asked for that exe's checksum; if none matches (or GitHub can't be read), the date decides: the oldest
    published after the exe was built (zips keep local times, hence the slack)."""
    built = datetime.fromtimestamp(exe.stat().st_mtime, timezone.utc)
    near = [r for r in rels if (t := _when(r.published)) and abs(t - built) < timedelta(days=3)][:4]
    if near and rels[0].size:
        mine = _crc(exe)
        for r in near:
            if crc_of(r, exe.name) == mine:
                return r
    later = [r for r in rels if (_when(r.published) or datetime.max.replace(tzinfo=timezone.utc)) >= built - timedelta(hours=6)]
    return later[-1] if later else rels[-1]


def download(url: str, dest: Path, size: int = 0, progress=None) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r, open(part, "wb") as f:
            total = int(r.headers.get("Content-Length") or size or 0)
            done = 0
            while chunk := r.read(1 << 16):
                f.write(chunk)
                done += len(chunk)
                if progress and total:
                    progress(done / total)
        if size and part.stat().st_size != size:
            raise UpdateError(f"download is {part.stat().st_size} bytes, expected {size}")
        os.replace(part, dest)
    except OSError as e:
        raise UpdateError(f"download failed: {e}") from e
    finally:
        part.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# ini files: add what a release adds, keep every value of yours

_SECTION = re.compile(r"^\s*\[\s*(.*?)\s*\]")
_KEY = re.compile(r"^\s*([^;#=\s][^=]*?)\s*=")


def _ini_sections(lines: list) -> list:
    """[(section name, [lines])]; lines before the first header are in section ''."""
    out = [("", [])]
    for line in lines:
        m = _SECTION.match(line)
        if m:
            out.append((m.group(1), [line]))
        else:
            out[-1][1].append(line)
    return out


def _ini_entries(block: list) -> list:
    """[(key, [its comment lines..., its line])] of one section's lines (after the header)."""
    entries, comments = [], []
    for line in block:
        s = line.strip()
        if s.startswith((";", "#")):
            comments.append(line)
        elif m := _KEY.match(line):
            entries.append((m.group(1), comments + [line]))
            comments = []
        else:
            comments = []
    return entries


def _lead_comments(prev_block: list) -> list:
    """The comment lines at the end of a section's block: they describe the section after it."""
    end = len(prev_block)
    while end and not prev_block[end - 1].strip():
        end -= 1
    start = end
    while start and prev_block[start - 1].strip().startswith((";", "#")):
        start -= 1
    return prev_block[start:end]


def merge_ini(mine: str, theirs: str) -> str:
    """mine plus the sections and keys only theirs has, each after its own comments."""
    nl = "\r\n" if "\r\n" in mine else "\n"
    my_secs = _ini_sections(mine.splitlines())
    their_secs = _ini_sections(theirs.splitlines())
    my_index = {name: i for i, (name, _) in enumerate(my_secs)}
    my_keys = {name: {k for k, _ in _ini_entries(lines[1:] if name else lines)} for name, lines in my_secs}
    added = False
    tail = []
    for i, (name, lines) in enumerate(their_secs):
        body = lines[1:] if name else lines
        if name not in my_index:
            if any(_KEY.match(x) for x in body):
                tail += [""] + _lead_comments(their_secs[i - 1][1]) + lines
                added = True
            continue
        missing = [x for k, ls in _ini_entries(body) if k not in my_keys[name] for x in ls]
        if missing:
            block = my_secs[my_index[name]][1]
            end = len(block)
            while end > 1 and not block[end - 1].strip():
                end -= 1
            block[end:end] = missing
            added = True
    if not added:
        return mine
    out = [x for _, lines in my_secs for x in lines]
    while out and not out[-1].strip():
        out.pop()
    return nl.join(out + tail) + nl


# ---------------------------------------------------------------------------
# Laying a release over its folder


def _matches(rel: str, patterns: list) -> bool:
    r = rel.lower()
    for p in patterns:
        p = p.lower().replace("\\", "/")
        if p.endswith("/"):
            if r.startswith(p):
                return True
        elif fnmatch.fnmatch(r, p) or ("/" not in p and fnmatch.fnmatch(r.rsplit("/", 1)[-1], p)):
            return True
    return False


def extract(zip_path: Path, staging: Path, strip: bool | None) -> Path:
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    root = staging.resolve()
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            target = (staging / info.filename).resolve()
            if root not in target.parents and target != root:
                raise UpdateError(f"unsafe path in the zip: {info.filename}")
        z.extractall(staging)
    entries = list(staging.iterdir())
    if strip is None:
        strip = len(entries) == 1 and entries[0].is_dir()
    if strip:
        if len(entries) != 1 or not entries[0].is_dir():
            raise UpdateError("the zip doesn't hold a single top folder")
        return entries[0]
    return staging


def lay_over(src_root: Path, target: Path, source: Source, backup: Path) -> list:
    """Copy the release in; returns the changed files. On error, puts back what it had changed."""
    done = []  # (dest, backup copy or None when the file is new)
    try:
        for f in sorted(p for p in src_root.rglob("*") if p.is_file()):
            rel = f.relative_to(src_root).as_posix()
            if _matches(rel, source.skip):
                continue
            dest = target / rel
            if dest.exists() and _matches(rel, source.keep):
                if _matches(rel, source.merge_ini):
                    mine = dest.read_bytes().decode("utf-8", "surrogateescape")
                    merged = merge_ini(mine, f.read_bytes().decode("utf-8", "surrogateescape"))
                    if merged != mine:
                        done.append((dest, _backup(dest, backup / rel)))
                        dest.write_bytes(merged.encode("utf-8", "surrogateescape"))
                continue
            if dest.exists():
                if dest.stat().st_size == f.stat().st_size and dest.read_bytes() == f.read_bytes():
                    continue
                saved = _backup(dest, backup / rel)
                done.append((dest, saved))
                shutil.copy2(f, dest)
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                done.append((dest, None))
                shutil.copy2(f, dest)
    except (OSError, UpdateError) as e:
        for dest, saved in reversed(done):
            try:
                if saved is None:
                    dest.unlink(missing_ok=True)
                else:
                    shutil.copy2(saved, dest)
            except OSError:
                pass
        raise UpdateError(f"{e} (the files changed so far were put back)") from e
    return [d for d, _ in done]


def _backup(dest: Path, to: Path) -> Path:
    to.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(dest, to)
    return to


# ---------------------------------------------------------------------------
# State, checks and installs


def load_state(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(path: Path, state: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def target_of(src: Source, app_dir: Path) -> Path:
    return Path(src.dir) if Path(src.dir).is_absolute() else (app_dir / src.dir).resolve()


BUILT = ("build", "nicolauncher")


def is_installed(src: Source, app_dir: Path) -> bool:
    target = target_of(src, app_dir)
    if src.kind == "git":
        return (target / ".git").is_dir()
    if src.kind in BUILT:
        return bool(src.version_file) and (target / src.version_file).is_file()
    if src.exe:
        return (target / src.exe).is_file()
    return target.is_dir() and any(target.iterdir())



def local_commit(src: Source, app_dir: Path) -> str | None:
    target = target_of(src, app_dir)
    if src.kind in BUILT:
        try:
            text = (target / src.version_file).read_text(encoding="utf-8")
            if src.version_key:
                return str(json.loads(text)[src.version_key]).strip() or None
            return text.split()[0].strip()
        except (OSError, IndexError, TypeError, KeyError, ValueError):
            return None
    try:
        out = subprocess.run(["git", "-C", str(target), "rev-parse", "HEAD"], capture_output=True, text=True,
                             timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return out.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def _get_text(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (" + USER_AGENT + ")"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.read().decode("utf-8", "replace")


def _version_key(v: str):
    return tuple(int(x) for x in re.findall(r"\d+", v))


def check(src: Source, app_dir: Path, state: dict, get_json=_get_json, get_text=_get_text) -> Result:
    """What there is to do for a source, without changing anything but a first record."""
    if not src.enabled:
        return Result(src, "disabled")
    present = is_installed(src, app_dir)
    if src.kind == "web":
        if not present:
            return Result(src, "not installed")
        try:
            mine = re.search(src.version_regex, (target_of(src, app_dir) / src.version_file).read_text(
                encoding="utf-8", errors="replace")).group(1)
        except (OSError, AttributeError, TypeError) as e:
            return Result(src, "failed", f"no version found in {src.version_file}: {e}")
        try:
            found = re.findall(src.page_regex, get_text(src.page))
        except OSError as e:
            return Result(src, "failed", f"couldn't reach {src.page}: {e}", mine)
        if not found:
            return Result(src, "failed", f"no version on {src.page}", mine)
        theirs = max(found, key=_version_key)
        if _version_key(theirs) <= _version_key(mine):
            return Result(src, "current", "", mine, mine)
        return Result(src, "available", "", mine, theirs, Release(theirs))
    if src.kind in ("git",) + BUILT:
        if not present:
            return Result(src, "not installed")
        mine = local_commit(src, app_dir)
        try:
            theirs = latest_commit(src, get_json)
        except UpdateError as e:
            return Result(src, "failed", str(e), mine)
        if mine and (theirs.startswith(mine) or mine.startswith(theirs)):
            return Result(src, "current", "", mine[:7], theirs[:7])
        return Result(src, "available", "", (mine or "?")[:7], theirs[:7], Release(theirs[:7]))
    if (src.only_if_installed or src.mode == "ask") and not present:
        return Result(src, "not installed")
    old = state.get(src.id, {}).get("tag")
    if src.version_file and present:
        try:
            text = (target_of(src, app_dir) / src.version_file).read_text(encoding="utf-8", errors="replace")
            old = re.search(src.version_regex, text).group(1) if src.version_regex else text.split()[0]
        except (OSError, AttributeError, IndexError) as e:
            return Result(src, "failed", f"no version found in {src.version_file}: {e}")
    try:
        rels = releases(src, get_json)
    except UpdateError as e:
        return Result(src, "failed", str(e), old)
    latest = rels[0]
    if src.version_file and present:
        if old.lstrip("vV") == latest.tag.lstrip("vV"):
            return Result(src, "current", "", old, latest.tag)
        return Result(src, "available", "", old, latest.tag, latest)
    if old is None and present and (src.only_if_installed or src.mode == "ask"):
        exe = target_of(src, app_dir) / src.exe if src.exe else None
        guess = guess_installed(rels, exe) if exe and exe.is_file() else latest
        state[src.id] = {"tag": guess.tag, "asset": guess.asset, "since": time.strftime("%Y-%m-%d %H:%M"),
                         "note": "found installed: matched by its exe" if exe else "found installed"}
        old = guess.tag
        if guess.tag == latest.tag:
            return Result(src, "adopted", "", None, latest.tag)
    if old == latest.tag:
        return Result(src, "current", "", old, latest.tag)
    return Result(src, "available", "", old, latest.tag, latest)


def apply(src: Source, rel: Release, app_dir: Path, state: dict, status=lambda msg, frac=None: None,
          fetch=None, launch=subprocess.Popen, opener=None) -> Result:
    """Install or update one source to rel."""
    fetch = fetch or download
    opener = opener or __import__("webbrowser").open
    target = target_of(src, app_dir)
    old = state.get(src.id, {}).get("tag")
    was_there = is_installed(src, app_dir)
    if src.self_update and was_there:
        exe = target / (src.exe or "")
        if not src.exe or not exe.is_file():
            return Result(src, "failed", f"{exe.name or 'the game'} not found: {exe}")
        launch([str(exe)], cwd=str(target))
        return Result(src, "started", src.self_update, old, rel.tag)
    if src.kind == "web":
        opener(src.page)
        return Result(src, "started", f"its page is open in your browser: download {rel.tag} there", old, rel.tag)
    if src.kind in BUILT:
        exe = app_dir / (src.launcher or "")
        if not src.launcher or not exe.is_file():
            return Result(src, "failed", f"{exe.name or 'its build tool'} not found: {exe}")
        launch([str(exe)], cwd=str(exe.parent), creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
        return Result(src, "started", f"{exe.name} opened: let it install or update", old, rel.tag)
    if src.kind == "git":
        url = f"https://github.com/{src.repo}.git"
        if was_there:
            steps = f"git -C '{target}' pull --ff-only"
        else:
            steps = f"git clone --branch {src.branch} '{url}' '{target}'"
        for n in src.needs:  # the ROMs the build wants, from the ArcadeGuns folder
            frm, to = app_dir / n["from"], target / n["to"]
            steps += (f"; if ((Test-Path '{frm}') -and -not (Test-Path '{to}')) "
                      f"{{ New-Item -ItemType Directory -Force '{to.parent}' | Out-Null; Copy-Item '{frm}' '{to}' }}")
        if src.setup:
            steps += f"; if ($?) {{ Set-Location '{target}'; {' '.join(src.setup)} }}"
        steps += "; Write-Host; Read-Host 'Done. Press Enter to close'"
        launch(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", steps],
               creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
        return Result(src, "started", "running in its own window", old, rel.tag)

    work = app_dir / "Updates"
    zip_path = work / "downloads" / rel.asset
    staging = work / "staging" / src.id
    backup_root = work / "backup" / src.id
    verb = "Updating" if was_there else "Installing"
    try:
        status(f"Downloading {src.name} {rel.tag}", 0.0)
        fetch(rel.url, zip_path, rel.size, lambda frac: status(f"Downloading {src.name} {rel.tag}", frac))
        status(f"{verb} {src.name} {rel.tag}", None)
        root = extract(zip_path, staging, src.strip_top_folder)
        if backup_root.exists():  # keep the last update's backup only
            shutil.rmtree(backup_root)
        target.mkdir(parents=True, exist_ok=True)
        changed = lay_over(root, target, src, backup_root / (old or "before-" + rel.tag))
        copied = copy_needs(src, app_dir, target)
    except (OSError, UpdateError, zipfile.BadZipFile) as e:
        return Result(src, "failed", str(e), old, rel.tag)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        zip_path.unlink(missing_ok=True)
    state[src.id] = {"tag": rel.tag, "asset": rel.asset, "since": time.strftime("%Y-%m-%d %H:%M")}
    detail = f"{len(changed)} files changed" + (f", {len(copied)} ROM files copied in" if copied else "")
    return Result(src, "updated" if was_there else "installed", detail, old, rel.tag)


def copy_needs(src: Source, app_dir: Path, target: Path) -> list:
    """Copies the files a port needs from the ArcadeGuns folder (its ROMs) when it has none of its own."""
    copied = []
    for n in src.needs:
        to = target / n["to"]
        frm = app_dir / n["from"]
        if not to.exists() and frm.is_file():
            to.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(frm, to)
            copied.append(to)
    return copied


def update_source(src: Source, app_dir: Path, state: dict, status=lambda msg, frac=None: None,
                  get_json=_get_json, fetch=None, force: bool = False) -> Result:
    """Check one source, and install what's new when it updates by itself (or force)."""
    r = check(src, app_dir, state, get_json)
    if r.action == "available" and (src.mode == "auto" or force) and src.kind == "release":
        return apply(src, r.release, app_dir, state, status, fetch)
    return r


def run_updates(sources: list, app_dir: Path, state_path: Path, status=lambda msg, frac=None: None,
                get_json=_get_json, fetch=None, force: bool = False) -> list:
    state = load_state(state_path)
    results = []
    for d in sources:
        src = Source.from_dict(d) if isinstance(d, dict) else d
        status(f"Checking {src.name}", None)
        before = json.dumps(state, sort_keys=True)
        r = update_source(src, app_dir, state, status, get_json, fetch, force)
        results.append(r)
        if json.dumps(state, sort_keys=True) != before:
            save_state(state_path, state)
    return results


def describe(r: Result) -> str:
    n = r.source.name
    return {
        "updated": f"{n}: updated {r.old_tag or '?'} -> {r.new_tag} ({r.detail})",
        "installed": f"{n}: installed {r.new_tag} ({r.detail})",
        "current": f"{n}: up to date ({r.new_tag})",
        "adopted": f"{n}: found installed, recorded as {r.new_tag}",
        "available": f"{n}: {r.new_tag} is out (you have {r.old_tag or '?'}): install it from the Menu",
        "not installed": f"{n}: not installed",
        "disabled": f"{n}: updates turned off",
        "failed": f"{n}: couldn't check or update: {r.detail}",
        "started": f"{n}: {r.detail}",
    }[r.action]
