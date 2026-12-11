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

"""Web links as a source for ``Client.download_media``.

Telegram files are downloaded over MTProto by the Rust core and never come through here. This module
is for the rest: a message that carries a link instead of a file, or a link passed in directly.

- HLS, DASH and Smooth Streaming manifests are downloaded by the official N_m3u8DL-RE
  (https://github.com/nilaoda/N_m3u8DL-RE), an HTTP program that cbgram runs but does not contain.
- A link straight to a media file (mp4, mkv, webm, ...) is fetched over plain HTTP
  (``direct_download``), because the released N_m3u8DL-RE cannot download those.

Which one is used is decided from the content, not from the extension.
"""

import asyncio
import collections
import inspect
import logging
import os
import re
import shutil
import tempfile
import threading
import time
from typing import Optional

import pyrogram
from pyrogram import direct_download
from pyrogram.downloader_binary import ensure_binary

log = logging.getLogger(__name__)

DISABLE_ENV = "CBGRAM_WEB_DOWNLOAD"

LINK = re.compile(r"https?://[^\s<>\"']+", re.I)
TELEGRAM_HOST = re.compile(r"^https?://(?:www\.)?(?:t|telegram)\.me(?:/|$)", re.I)

# Names the downloader adds an extension to by itself
MEDIA_EXTENSIONS = {
    ".mp4", ".m4v", ".mkv", ".webm", ".mov", ".avi", ".flv", ".ts",
    ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wav", ".mka",
}

# Subtitles, logs and the like next to the media: never the file that was asked for
SIDE_EXTENSIONS = {".json", ".log", ".txt", ".srt", ".vtt", ".ass", ".downloading", ".meta", ".tmp"}


def find_url(source) -> Optional[str]:
    """The web link ``source`` stands for, or None when it is not one.

    A string counts only when the whole string is a link (anything else is a file id). A message
    counts only when it has no Telegram media: then the first link in its text or caption is used.
    t.me links are never downloaded from the web.
    """
    if os.environ.get(DISABLE_ENV, "1").strip().lower() in ("0", "false", "no", "off"):
        return None

    if isinstance(source, str):
        text = source.strip()
        found = LINK.fullmatch(text)

        return text if found and not TELEGRAM_HOST.match(text) else None

    text = getattr(source, "text", None) or getattr(source, "caption", None)

    for found in LINK.finditer(str(text or "")):
        link = found.group(0).rstrip(").,;:!?]}>")

        if not TELEGRAM_HOST.match(link):
            return link

    return None


def pick_output(directory: str) -> Optional[str]:
    """The finished media file in ``directory``: its largest file that is not a side product."""
    best, best_size = None, -1

    for entry in os.scandir(directory):
        if entry.is_file() and os.path.splitext(entry.name)[1].lower() not in SIDE_EXTENSIONS:
            size = entry.stat().st_size

            if size > best_size:
                best, best_size = entry.path, size

    return best


def summarize(lines) -> str:
    """The few lines of the downloader's output that say what went wrong."""
    lines = [line.strip() for line in lines if not line.lstrip().startswith(("at ", "---"))]
    named = [line for line in lines if "ERROR" in line or "Unhandled exception" in line or "WARN" in line]

    return " | ".join((named or lines)[-3:])[:600] or "no output"


async def _call(progress, current, total, args):
    if inspect.iscoroutinefunction(progress):
        await progress(current, total, *args)
    else:
        await asyncio.get_running_loop().run_in_executor(None, lambda: progress(current, total, *args))


async def _stream(url, work, name, progress=None, progress_args=(), extra=(), keep_tmp=False, want_output=True, env_extra=None):
    """HLS / DASH / Smooth Streaming through N_m3u8DL-RE.

    ``keep_tmp`` leaves the program's temp folder for the caller to clean up, and ``want_output=False`` is for a
    caller that collects the pieces itself (``--skip-merge``), so no finished file is expected."""
    binary = await ensure_binary()
    tmp = os.path.join(work, ".tmp")
    os.makedirs(tmp)

    command = [
        binary, url, "--save-dir", work, "--tmp-dir", tmp,
        "--auto-select",       # otherwise it asks which track to use and waits forever
        "--no-ansi-color", "--no-log",
    ]

    if name:
        stem, ext = os.path.splitext(name)
        command += ["--save-name", stem if ext.lower() in MEDIA_EXTENSIONS else name]

    command += list(extra)

    # The program draws a live progress display. A bot's machine has no real terminal (TERM unset
    # under systemd or Docker, "linux" on a console) and then the display crashes the program
    # most of the time, so it is always told this is an xterm
    process = await asyncio.create_subprocess_exec(
        *command, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT, env=dict(os.environ, TERM="xterm", **(env_extra or {})), limit=1 << 20
    )

    tail = collections.deque(maxlen=60)

    try:
        async for line in process.stdout:
            text = line.decode("utf-8", "replace").rstrip()

            if text:
                tail.append(text)

        code = await process.wait()
    except BaseException:
        # cancelled, or anything else: never leave the program running
        if process.returncode is None:
            process.kill()
            await process.wait()

        raise

    if not keep_tmp:
        shutil.rmtree(tmp, ignore_errors=True)

    if code != 0:
        raise RuntimeError(f"N_m3u8DL-RE failed (exit code {code}): {summarize(tail)}")

    if not want_output:
        return None

    path = pick_output(work)

    if path is None:
        raise RuntimeError(f"N_m3u8DL-RE failed (exit code {code}): {summarize(tail)}")

    return path


async def _direct(url, work, name, extension, progress, progress_args):
    """A plain link to a media file."""
    loop = asyncio.get_running_loop()
    cancel = threading.Event()
    last = [0.0]

    def report(current, total):
        # Runs in the download thread. The callback's own exception (StopTransmission from
        # stop_transmission()) is raised here, which ends the download
        now = time.monotonic()

        if total and current >= total or now - last[0] >= 0.5:
            last[0] = now
            asyncio.run_coroutine_threadsafe(_call(progress, current, total, progress_args), loop).result()

    try:
        return await asyncio.to_thread(
            direct_download.download, url, work, name, None, extension, None, cancel, 60,
            report if progress else None
        )
    finally:
        cancel.set()


async def download(client: "pyrogram.Client", url: str, directory: str, name: str = "",
                   progress=None, progress_args: tuple = ()) -> Optional[str]:
    """Download ``url`` into ``directory`` and return the path, or None when it was stopped with
    :meth:`~pyrogram.Client.stop_transmission`. Same contract as the Telegram path of
    ``download_media``."""
    os.makedirs(directory, exist_ok=True)

    # beside the destination, so the last step is a rename and never a copy
    work = tempfile.mkdtemp(prefix=".web-", dir=directory)

    try:
        try:
            media = await asyncio.wait_for(asyncio.to_thread(direct_download.probe, url, None, 30), 35)
        except Exception as e:
            # let the stream downloader try: it may cope where a plain request did not
            log.info("could not look at %s (%s)", url, e)
            media = None

        if media is not None and media.direct:
            path = await _direct(url, work, name, media.extension, progress, progress_args)
        else:
            path = await _stream(url, work, name, progress, progress_args)

        final = os.path.abspath(os.path.join(directory, os.path.basename(path)))
        os.replace(path, final)

        return final
    except (pyrogram.StopTransmission, InterruptedError):
        return None
    finally:
        shutil.rmtree(work, ignore_errors=True)
