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

"""Telegram files through N_m3u8DL-RE: the download route of cbgram.

Telegram speaks MTProto and N_m3u8DL-RE speaks HTTP, so the two meet in cbcrypto's native bridge: a loopback HTTP
server written in Rust that answers ``Range`` requests with the transfer engine (engine -> bounded RAM -> socket,
no temp file, no Python in the data path). Every file gets its own unguessable temporary link, and N_m3u8DL-RE
(the multi-format fork, https://github.com/abhiadi23/N-m3u8dl-multi) fetches it in several pieces at once.

``direct`` (default)
    The fork downloads a plain file by itself: ranged blocks, written in order into one output file. Nothing to
    merge, one copy on disk, a small fixed window in RAM. It sniffs the first bytes though, so two kinds of file
    would be mistaken for something else: MPEG-TS (taken for a live stream) and text that opens like a playlist
    (parsed instead of saved). Those take the ``playlist`` way.

``playlist``
    The file is described as an HLS playlist whose segments are byte ranges of the one link, which any build of
    the program downloads and never looks inside. The program writes each segment as ``NN.ts.tmp`` and renames it
    to ``NN.ts`` when complete; a stitcher joins finished segments into the output file *while the download runs*
    and deletes each at once, so the disk still holds about one copy and there is no merge step at the end.
    ``CBGRAM_NRE_MODE=playlist`` uses it for everything (for a build without direct-file support, like the
    upstream releases up to v0.6.0-beta). Note: this way needs ffmpeg installed, because the program probes the
    first segment with it (checked up front, with a clear error). Direct mode never uses ffmpeg.

There is no other download path for what this module serves: when the route fails, the error is raised. Only
files that cannot be fetched over HTTP at all (``in_memory`` and files of unknown size) use the Rust engine
directly (see ``routes``).

Many files at once are queued so that the program's processes and the bridge's engine jobs stay within limits.

N_m3u8DL-RE (c) 2022 nilaoda, MIT License: see ``third_party/N_m3u8DL-RE/LICENSE``.
"""
import asyncio
import errno
import logging
import os
import re
import shutil
import tempfile
import time
from typing import Callable, Optional

import pyrogram
from pyrogram import core_transfer, web_download
from pyrogram.file_id import FileId

log = logging.getLogger(__name__)

MIB = 1024 * 1024
SEGMENT = int(float(os.environ["CBGRAM_NRE_SEGMENT_MIB"]) * MIB) if os.environ.get("CBGRAM_NRE_SEGMENT_MIB") else 0
# ^ bytes per segment; 0 (default) = sized per file, see _segment_for
SEGMENT_MIN = 4 * MIB
SEGMENT_MAX = 64 * MIB
THREADS = int(os.environ.get("CBGRAM_NRE_THREADS", 32))    # N_m3u8DL-RE's threads. They are NOT Telegram connections:
#   a download keeps core_transfer.DOWNLOAD_POOL (4) connections whatever this is, each carrying 8 requests in flight
#   (4 being received + 4 queued behind them = 32 requests for one download)
PREFETCH = max(1, int(os.environ.get("CBGRAM_NRE_PREFETCH", 4)))   # N_m3u8DL-RE asks for blocks this many times further
#   ahead than the 4 the bridge works on: the rest wait in the bridge's queue (no RAM, no extra connection) and a
#   connection that finishes a block finds its next request already there. Never more than THREADS requests.
MODE = os.environ.get("CBGRAM_NRE_MODE", "auto").strip().lower()   # auto | direct | playlist
CONCURRENCY = int(os.environ.get("CBGRAM_NRE_CONCURRENCY", 0))      # 0: as many as the bridge can serve
# Files smaller than this skip N_m3u8DL-RE and use the Rust engine directly. 0 (the default) sends every file
# through the program. Starting it costs about 0.2-0.4 s and 36 MiB per file and a file below one segment (4 MiB)
# has nothing to split, so for a bulk of tiny files a value like 4 saves time; it is a size rule, not a fallback.
MIN_BYTES = int(float(os.environ.get("CBGRAM_NRE_MIN_MIB", 0)) * MIB)
# the program is a .NET one: ask its garbage collector for the small footprint (it moves little data itself)
NRE_ENV = {"DOTNET_gcConcurrent": "0", "DOTNET_GCConserveMemory": "5", "DOTNET_TieredPGO": "0"}

# What the fork's first-bytes sniffing would take for something else than a plain file: MPEG-TS (a live stream to
# it) and the playlist / manifest formats. These are the only files that take the playlist way. Text, subtitles,
# json, xml and the like are plain files for it (the bridge marks every answer as an attachment), and the playlist
# way is not safe for them: N_m3u8DL-RE reads them as subtitles and stops ("Bad vtt").
SNIFFED_EXTENSIONS = {".ts", ".m2ts", ".mts", ".m3u8", ".m3u", ".mpd", ".ism", ".ismc", ".isml"}
SNIFFED_MIME_PARTS = ("mp2t", "mpegurl", "dash+xml", "ms-sstr")
POLL = 0.1                                                    # how often the stitcher looks for finished segments

# a finished segment: digits and an extension, but never the ``.tmp`` of one still being written
SEGMENT_FILE = re.compile(r"^(\d+)\.(?!tmp$)[A-Za-z0-9]+$")
SEGMENT_PART = re.compile(r"^\d+\.[A-Za-z0-9]+\.tmp$")


def mode_for(file_name: str, mime: str = "") -> str:
    """``direct`` or ``playlist`` for this file (see the module text)."""
    if MODE in ("direct", "playlist"):
        return MODE

    if os.path.splitext(file_name or "")[1].lower() in SNIFFED_EXTENSIONS:
        return "playlist"

    mime = (mime or "").lower()

    if any(part in mime for part in SNIFFED_MIME_PARTS):
        return "playlist"

    return "direct"


def _segment_for(file_size: int, pool: int, depth: int, chunk: int) -> int:
    """Bytes in one segment (playlist way) or one ranged block (direct way) of this file.

    A segment is served by ONE engine job on ONE Telegram connection, and that job can only keep as many requests in
    flight as the segment has chunks. A 4 MiB segment is 4 chunks, so a connection that should carry 20-30 requests
    would sit at 4 and the round trip would set the speed. So a segment is as many chunks as the connection's depth,
    but never so big that the file has fewer segments than connections (a small file must still use all of them), and
    never over SEGMENT_MAX (the ordered writer keeps finished segments in RAM). Whole MiB, like N_M3U8DL_RE_BLOCK_MIB."""
    if SEGMENT:
        return max(MIB, SEGMENT)

    deep = max(1, depth) * chunk
    spread = file_size // max(1, pool)
    return max(SEGMENT_MIN, min(SEGMENT_MAX, deep, spread)) // MIB * MIB


_gates = {}


def _gate() -> asyncio.Semaphore:
    """How many downloads run at once: each runs at most DOWNLOAD_POOL engine jobs at a time (one per Telegram
    connection, however many threads N_m3u8DL-RE has) and the bridge runs a fixed number of jobs (8 unless
    CBCRYPTO_BRIDGE_MAX_JOBS says otherwise), so more downloads would only wait inside it."""
    loop = asyncio.get_running_loop()

    if loop not in _gates:
        for old in [l for l in _gates if l.is_closed()]:
            del _gates[old]

        limit = CONCURRENCY

        if limit < 1:
            try:
                limit = core_transfer.cbcrypto.bridge_jobs()[1] // max(1, min(THREADS, core_transfer.DOWNLOAD_POOL))
            except Exception:
                limit = 2

        _gates[loop] = asyncio.Semaphore(max(limit, 1))

    return _gates[loop]


def _ffmpeg() -> Optional[str]:
    """The ffmpeg that N_m3u8DL-RE finds (it looks on PATH): its playlist way probes the first segment with it."""
    return shutil.which("ffmpeg")


def routes(file_size: int, in_memory: bool = False) -> bool:
    """Whether this download goes through N_m3u8DL-RE. It does, except for the two cases an HTTP downloader cannot
    serve: a download into memory (there is no file for it to write) and a file of unknown size (it needs the
    size to cut the file into pieces), and files below CBGRAM_NRE_MIN_MIB when that is set."""
    return bool(file_size) and not in_memory and file_size >= MIN_BYTES


class _Stitcher:
    """Joins N_m3u8DL-RE's finished segment files, in order, into one output file while the download runs."""

    def __init__(self, tmp: str, out: str, size: int, segment: int):
        self.tmp, self.out, self.size, self.segment = tmp, out, size, segment
        self.total = -(-size // segment)
        self.next = 0
        self.merged = 0
        self.closing = False
        self._dir = None
        self._fd = None

    def open(self):
        self._fd = os.open(self.out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)

        try:
            # claim the space now: a full disk fails here, at the start, and not at 90%
            os.posix_fallocate(self._fd, 0, self.size)
        except AttributeError:
            pass
        except OSError as e:
            if e.errno not in (errno.EOPNOTSUPP, errno.ENOSYS, errno.EINVAL):
                raise

    def close(self):
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def _locate(self) -> Optional[str]:
        if self._dir and os.path.isdir(self._dir):
            return self._dir

        for root, _, files in os.walk(self.tmp):
            if any(SEGMENT_FILE.match(f) or SEGMENT_PART.match(f) for f in files):
                self._dir = root

                return root

        return None

    def _append(self, path: str, length: int):
        with open(path, "rb", buffering=0) as f:
            done = 0

            while done < length:
                try:
                    n = os.copy_file_range(f.fileno(), self._fd, length - done, done, self.merged + done)
                except (AttributeError, OSError) as e:
                    if isinstance(e, OSError) and e.errno not in (
                            errno.ENOSYS, errno.EXDEV, errno.EINVAL, errno.EOPNOTSUPP, errno.EPERM):
                        raise

                    return self._append_copy(f, done, length)

                if n == 0:
                    raise RuntimeError(f"segment {path} ended after {done} of {length} bytes")

                done += n

    def _append_copy(self, f, done: int, length: int):
        """The same copy for kernels without copy_file_range: one 1 MiB buffer."""
        view = memoryview(bytearray(MIB))
        f.seek(done)

        while done < length:
            n = f.readinto(view[:min(MIB, length - done)])

            if not n:
                raise RuntimeError(f"segment ended after {done} of {length} bytes")

            os.pwrite(self._fd, view[:n], self.merged + done)
            done += n

    def step(self) -> int:
        """Append every segment that is complete and next in line; delete each one. Returns how many."""
        d = self._locate()

        if d is None:
            return 0

        ready = {}

        with os.scandir(d) as entries:
            for e in entries:
                m = SEGMENT_FILE.match(e.name)

                if m:
                    ready[int(m.group(1))] = e.path

        count = 0

        while self.next in ready:
            if self.next >= self.total:
                raise RuntimeError(f"N_m3u8DL-RE produced segment {self.next}, the file has {self.total}")

            path = ready[self.next]
            want = min(self.segment, self.size - self.next * self.segment)
            have = os.path.getsize(path)

            if have != want:
                raise RuntimeError(f"segment {self.next} has {have} bytes, expected {want}")

            self._append(path, want)
            os.unlink(path)
            self.next += 1
            self.merged += want
            count += 1

        return count

    async def run(self):
        """Runs until ``closing`` is set (N_m3u8DL-RE has exited) and one more pass finds nothing."""
        while True:
            count = await asyncio.to_thread(self.step)

            if self.closing and count == 0:
                break

            if count == 0:
                await asyncio.sleep(POLL)

        if self.next != self.total or self.merged != self.size:
            raise RuntimeError(f"N_m3u8DL-RE left {self.total - self.next} of {self.total} segments "
                               f"({self.merged} of {self.size} bytes); is its temp layout the one this expects?")


async def _watch(total, progress, progress_args, task, stopped, measure):
    """Report how much has been served, and let the callback stop the download."""
    try:
        while not task.done():
            await asyncio.sleep(0.5)
            await web_download._call(progress, min(measure(), total), total, progress_args)
    except pyrogram.StopTransmission:
        stopped.append(True)
        task.cancel()
    except Exception as e:
        stopped.append(e)
        task.cancel()


def _why(token) -> str:
    """What the bridge saw go wrong with this file (the last Telegram error), for the message of a failure."""
    try:
        return core_transfer.cbcrypto.bridge_status(token)[2] or ""
    except Exception:
        return ""


async def download(client: "pyrogram.Client", media, file_size: int, directory: str, file_name: str,
                   progress: Optional[Callable], progress_args: tuple) -> Optional[str]:
    """Download a Telegram file through N_m3u8DL-RE and return its path, or None when the progress callback stopped
    it. Any failure is raised; nothing else is tried."""
    if not core_transfer.native_bridge_supported(client):
        raise RuntimeError(
            "downloads need cbcrypto >= 0.8.0 (its native HTTP bridge) and a client the Rust core can serve "
            "(no proxy); neither is the case here"
        )

    async with _gate():
        return await _download(client, media, file_size, directory, file_name, progress, progress_args)


async def _download(client, media, file_size, directory, file_name, progress, progress_args):
    os.makedirs(directory, exist_ok=True)
    work = tempfile.mkdtemp(prefix=".nre-", dir=directory)
    stopped = []
    token = None
    stitcher = None
    tasks = []

    try:
        file_id = FileId.decode(media.file_id)
        mime = getattr(media, "mime_type", None) or "application/octet-stream"
        mode = mode_for(file_name, mime)

        if mode == "playlist" and not _ffmpeg():
            raise RuntimeError(
                f"{file_name!r} is a kind of file that N_m3u8DL-RE can only take as a playlist (MPEG-TS, playlists "
                f"and text), and that way reads the first segment with ffmpeg, which is not installed here "
                f"(Termux: pkg install ffmpeg; Heroku: add an ffmpeg buildpack). Normal files (mkv, mp4, zip, ...) "
                f"need no ffmpeg."
            )

        _, token = await core_transfer.native_register(client, file_id, file_size, file_name, mime, jobs=THREADS)
        pool, depth, chunk = core_transfer.native_profile(token) or (core_transfer.DOWNLOAD_POOL, core_transfer.DL_INFLIGHT_MIN, MIB)
        segment = _segment_for(file_size, pool, depth, chunk)
        source = core_transfer.cbcrypto.bridge_url(token, mode == "playlist", segment)
        measure = lambda: core_transfer.cbcrypto.bridge_stats(token)["bytes_sent"]
        t_start = time.perf_counter()
        log.warning("[cbgram] download via N_m3u8DL-RE (%s): %.0f MiB, %d threads, %d connections x %d in flight, "
                    "%dx ask-ahead, %d MiB segments", mode, file_size / MIB, THREADS, pool, depth, PREFETCH, segment // MIB)

        # the program's own HTTP connections to the bridge: as many as the bridge serves jobs at once (one per Telegram
        # connection), and its ranged blocks are one segment each
        env = dict(NRE_ENV, N_M3U8DL_RE_MAX_CONNECTIONS=str(max(1, min(THREADS, pool))),
                   N_M3U8DL_RE_PREFETCH=str(PREFETCH),
                   N_M3U8DL_RE_BLOCK_MIB=str(max(1, min(64, segment // MIB))))
        extra = ["--thread-count", str(THREADS)]
        name = "out.bin"                       # whatever it is called, it is renamed to file_name at the end

        if mode == "playlist":
            stitcher = _Stitcher(os.path.join(work, ".tmp"), os.path.join(work, "output.part"), file_size, segment)
            stitcher.open()
            extra += ["--skip-merge", "--del-after-done", "false"]
            name = "bridge"

        nre = asyncio.ensure_future(web_download._stream(
            source, work, name, extra=extra, keep_tmp=True, want_output=mode == "direct", env_extra=env
        ))
        tasks.append(nre)
        stitching = asyncio.ensure_future(stitcher.run()) if stitcher else None

        if stitching:
            tasks.append(stitching)

        if progress:
            tasks.append(asyncio.ensure_future(_watch(file_size, progress, progress_args, nre, stopped, measure)))

        try:
            # the stitcher only ends on its own when it has failed (full disk, a bad segment): then stop the program
            while not nre.done():
                waiting = {nre} | ({stitching} if stitching and not stitching.done() else set())
                await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)

                if stitching and stitching.done() and not nre.done():
                    nre.cancel()
                    await asyncio.gather(nre, return_exceptions=True)
                    stitching.result()

            path = await nre

            if stitching:
                stitcher.closing = True
                await stitching
                path = stitcher.out
        except asyncio.CancelledError:
            if not stopped:
                raise                         # the caller cancelled us

            path = None

        if stopped:
            if stopped[0] is True:
                return None

            raise stopped[0]

        if os.path.getsize(path) != file_size:
            raise RuntimeError(f"got {os.path.getsize(path)} bytes instead of {file_size}")

        final = os.path.abspath(os.path.join(directory, file_name))
        os.replace(path, final)

        try:
            took = max(time.perf_counter() - t_start, 1e-3)
            st = core_transfer.cbcrypto.bridge_stats(token)
            log.warning("[cbgram] download done (N_m3u8DL-RE): %.1f MiB in %.1fs = %.1f MiB/s | %d requests, %d asked at once at most, "
                        "%d refused, %.1f MiB fetched twice", file_size / MIB, took, file_size / MIB / took, st["requests"],
                        st["peak"], st["rejected"], max(0, st["engine_bytes"] - st["bytes_sent"]) / MIB)
        except Exception:
            pass

        return final
    except asyncio.CancelledError:
        raise
    except Exception as e:
        reason = _why(token) if token else ""

        if reason and reason not in str(e):
            raise type(e)(f"{e} (Telegram said: {reason})") from e

        raise
    finally:
        for task in tasks:
            task.cancel()

        await asyncio.gather(*tasks, return_exceptions=True)

        if token:
            core_transfer.cbcrypto.bridge_remove(token)

        if stitcher:
            stitcher.close()

        shutil.rmtree(work, ignore_errors=True)
