#  Pyrogram - Telegram MTProto API Client Library for Python
#  Copyright (C) 2017-present Dan <https://github.com/delivrance>
#
#  This file is part of Pyrogram.
#
#  Pyrogram is free software: you can redistribute it and/or modify
#  it under the terms of the GNU Lesser General Public License as published
#  by the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  Pyrogram is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU Lesser General Public License for more details.
#
#  You should have received a copy of the GNU Lesser General Public License
#  along with Pyrogram.  If not, see <http://www.gnu.org/licenses/>.

"""Finds, and if needed fetches, the official N_m3u8DL-RE release.

cbgram carries none of N_m3u8DL-RE's code. The program is downloaded from the upstream
repository's GitHub releases the first time it is needed and kept in a cache folder.
"""

import asyncio
import hashlib
import io
import json
import logging
import os
import platform
import shutil
import stat
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import List, NamedTuple, Optional

log = logging.getLogger(__name__)

# The multi-format fork of nilaoda's N_m3u8DL-RE (MIT): upstream master plus a wider list of plain-file types.
# Override with CBGRAM_NRE_REPO=owner/name (for example the upstream project).
REPO = os.environ.get("CBGRAM_NRE_REPO", "abhiadi23/N-m3u8dl-multi")
BINARY_ENV = "N_M3U8DL_RE_PATH"
HOME_ENV = "CBGRAM_HOME"
NO_INSTALL_ENV = "CBGRAM_NO_AUTO_INSTALL"
BINARY_NAMES = ("N_m3u8DL-RE", "N_m3u8DL-RE.exe")

_install_lock = None


class Asset(NamedTuple):
    name: str
    url: str
    sha256: Optional[str] = None


def platform_tag() -> str:
    """The os-arch part of the upstream asset names, e.g. ``linux-x64``."""
    machine = platform.machine().lower()
    arm = machine in ("arm64", "aarch64")
    x64 = machine in ("x86_64", "amd64")

    if sys.platform.startswith("win"):
        system = "win"
    elif sys.platform == "darwin":
        system = "osx"
    elif hasattr(sys, "getandroidapilevel"):
        system = "android-bionic"
    elif sys.platform.startswith("linux"):
        system = "linux"
    else:
        raise RuntimeError(f"no N_m3u8DL-RE release for {sys.platform}")

    if arm:
        return f"{system}-arm64"

    if x64:
        return f"{system}-x64"

    raise RuntimeError(f"no N_m3u8DL-RE release for {sys.platform} on {machine}")


def cache_dir() -> Path:
    """Where the downloaded program is kept."""
    base = os.environ.get(HOME_ENV)

    if base:
        return Path(base) / "N_m3u8DL-RE"

    if sys.platform.startswith("win"):
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        root = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")

    return root / "cbgram" / "N_m3u8DL-RE"


def find_binary(binary_path: Optional[str] = None) -> str:
    """Locate an N_m3u8DL-RE that is already on this machine.

    Order: the explicit argument, the ``N_M3U8DL_RE_PATH`` environment variable,
    ``PATH``, the folder cbgram downloads it into, then ``pyrogram/bin``.
    """
    candidates = [binary_path, os.environ.get(BINARY_ENV)]
    candidates.extend(shutil.which(name) for name in BINARY_NAMES)
    candidates.extend(str(cache_dir() / name) for name in BINARY_NAMES)
    candidates.extend(str(Path(__file__).parent / "bin" / name) for name in BINARY_NAMES)

    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            return os.path.abspath(candidate)

    raise FileNotFoundError(
        "N_m3u8DL-RE was not found. Let cbgram download it (auto_install=True), install it from "
        f"https://github.com/{REPO}/releases and put it on PATH, set {BINARY_ENV}, or pass binary_path="
    )


def pick_asset(assets: List[Asset], tag: Optional[str] = None) -> Optional[Asset]:
    """The release file for this platform: an archive whose name contains ``-<os-arch>_``."""
    needle = f"_{tag or platform_tag()}_"

    for asset in assets:
        if needle in asset.name and asset.name.endswith((".zip", ".tar.gz")):
            return asset

    return None


def _get(url: str, accept: Optional[str] = None, limit: int = 1 << 28) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "cbgram"})

    if accept:
        request.add_header("Accept", accept)

    token = os.environ.get("GITHUB_TOKEN")

    if token and url.startswith("https://api.github.com/"):
        request.add_header("Authorization", f"Bearer {token}")

    with urllib.request.urlopen(request, timeout=60) as response:
        data = response.read(limit + 1)

    if len(data) > limit:
        raise RuntimeError("download is larger than expected")

    return data


def _assets_from_api() -> List[Asset]:
    """The newest release that has files, prereleases included; upstream ships betas."""
    releases = json.loads(_get(
        f"https://api.github.com/repos/{REPO}/releases?per_page=5", "application/vnd.github+json"
    ))

    for release in releases:
        if release.get("draft"):
            continue

        found = []

        for item in release.get("assets", []):
            digest = item.get("digest") or ""
            found.append(Asset(
                item["name"], item["browser_download_url"],
                digest[len("sha256:"):] if digest.startswith("sha256:") else None
            ))

        if found:
            return found

    return []


def _assets_from_page() -> List[Asset]:
    """Fallback when the API is rate limited: read the public release page instead."""
    import re

    request = urllib.request.Request(f"https://github.com/{REPO}/releases/latest", headers={"User-Agent": "cbgram"})

    with urllib.request.urlopen(request, timeout=60) as response:
        tag = response.geturl().rstrip("/").rsplit("/", 1)[-1]

    page = _get(f"https://github.com/{REPO}/releases/expanded_assets/{tag}").decode("utf-8", "replace")
    prefix = f"/{REPO}/releases/download/{tag}/"

    return [
        Asset(path.rsplit("/", 1)[-1], "https://github.com" + path)
        for path in dict.fromkeys(re.findall(r'href="(' + re.escape(prefix) + r'[^"]+)"', page))
    ]


def list_assets() -> List[Asset]:
    try:
        assets = _assets_from_api()
    except Exception as e:
        log.info("GitHub API unavailable (%s), reading the release page", e)
        assets = []

    return assets or _assets_from_page()


def extract(data: bytes, name: str, target: Path) -> Path:
    """Write the program out of the archive. Only the one executable is taken, so a
    crafted archive cannot place files anywhere else."""
    wanted = set(BINARY_NAMES)

    if name.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            member = next((m for m in archive.namelist() if os.path.basename(m) in wanted), None)
            content = archive.read(member) if member else None
            member = os.path.basename(member) if member else None
    else:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            info = next((m for m in archive.getmembers() if m.isfile() and os.path.basename(m.name) in wanted), None)
            content = archive.extractfile(info).read() if info else None
            member = os.path.basename(info.name) if info else None

    if not member:
        raise RuntimeError(f"{name} does not contain N_m3u8DL-RE")

    target.mkdir(parents=True, exist_ok=True)
    final = target / member

    # write beside the final name and rename, so another process never sees a half file
    handle, partial = tempfile.mkstemp(dir=target, prefix=".partial-")

    with os.fdopen(handle, "wb") as f:
        f.write(content)

    os.chmod(partial, os.stat(partial).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    os.replace(partial, final)

    return final


def _install() -> str:
    assets = list_assets()
    asset = pick_asset(assets)

    if asset is None:
        raise RuntimeError(
            f"no N_m3u8DL-RE release file for {platform_tag()} in {len(assets)} files at github.com/{REPO}/releases. "
            f"If that repository has no release yet, run its 'Build Latest' workflow with doRelease on, or put a "
            f"binary on PATH / set {BINARY_ENV}"
        )

    log.info("Downloading %s from %s", asset.name, asset.url)
    data = _get(asset.url)

    if asset.sha256 and hashlib.sha256(data).hexdigest() != asset.sha256.lower():
        raise RuntimeError(f"{asset.name} does not match the checksum GitHub lists for it")

    return str(extract(data, asset.name, cache_dir()))


async def ensure_binary(binary_path: Optional[str] = None, auto_install: bool = True) -> str:
    """:func:`find_binary`, and when nothing is found, download the official release."""
    global _install_lock

    try:
        return find_binary(binary_path)
    except FileNotFoundError:
        if not auto_install or os.environ.get(NO_INSTALL_ENV) or binary_path:
            raise

    if _install_lock is None:
        _install_lock = asyncio.Lock()

    async with _install_lock:
        try:
            return find_binary()
        except FileNotFoundError:
            pass

        try:
            return await asyncio.to_thread(_install)
        except Exception as e:
            raise FileNotFoundError(
                f"N_m3u8DL-RE was not found and downloading it from github.com/{REPO} failed: {e}"
            ) from e
