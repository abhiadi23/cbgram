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

"""Telegram files through N_m3u8DL-RE (opt-in).

Telegram speaks MTProto and N_m3u8DL-RE speaks HTTP, so the two meet in cbgram's own stream server:
it listens on 127.0.0.1, answers HTTP Range requests with the Rust engine, and N_m3u8DL-RE is pointed at
it. The released N_m3u8DL-RE cannot download a plain mp4 or mkv, but it can download an HLS playlist, so
the file is described as a playlist whose segments are byte ranges of that one local URL. With
``--binary-merge`` the pieces are joined back byte for byte (the result is the original file; N_m3u8DL-RE
just names it .ts, so it is renamed).

This is slower and needs more disk than the direct download (see ``download_media``), which is why it is
off unless ``CBGRAM_VIA_N_M3U8DL=1`` is set. If anything fails, the direct download runs instead.
"""

import asyncio
import logging
import os
import shutil
import tempfile
from typing import Awaitable, Callable, Optional

import pyrogram
from pyrogram import core_transfer, web_download
from pyrogram.file_id import FileId

log = logging.getLogger(__name__)

ENABLE_ENV = "CBGRAM_VIA_N_M3U8DL"

MIB = 1024 * 1024
SEGMENT = int(float(os.environ.get("CBGRAM_NRE_SEGMENT_MIB", 4)) * MIB)
THREADS = int(os.environ.get("CBGRAM_NRE_THREADS", 4))     # the stream server runs up to 4 jobs per file


def enabled(file_size: int) -> bool:
    """Whether Telegram downloads of this size go through N_m3u8DL-RE."""
    return bool(file_size) and os.environ.get(ENABLE_ENV, "0").strip().lower() in ("1", "true", "yes", "on")


def playlist(url: str, size: int, segment: int = SEGMENT) -> str:
    """An HLS playlist whose segments are consecutive byte ranges of ``url``."""
    lines = ["#EXTM3U", "#EXT-X-VERSION:4", "#EXT-X-TARGETDURATION:1", "#EXT-X-MEDIA-SEQUENCE:0",
             "#EXT-X-PLAYLIST-TYPE:VOD"]

    for start in range(0, size, segment):
        lines += [f"#EXT-X-BYTERANGE:{min(segment, size - start)}@{start}", "#EXTINF:1.0,", url]

    lines.append("#EXT-X-ENDLIST")

    return "\n".join(lines) + "\n"


async def server_for(client: "pyrogram.Client"):
    """The local stream server for this client, started on a free port of 127.0.0.1 the first time."""
    lock = client.__dict__.setdefault("_nre_bridge_lock", asyncio.Lock())

    async with lock:
        server = getattr(client, "_nre_bridge", None)

        if server is None:
            from pyrogram.stream_server import StreamServer

            server = StreamServer(client, "127.0.0.1", 0, mode="memory")
            await server.start()
            server.public_url = f"http://127.0.0.1:{server._server.sockets[0].getsockname()[1]}"
            client._nre_bridge = server

        return server


def _downloaded(directory: str) -> int:
    total = 0

    for root, _, files in os.walk(directory):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass

    return total


async def _watch(work, total, progress, progress_args, task, stopped, measure=None):
    """Report how much N_m3u8DL-RE has fetched, and let the callback stop the download."""
    try:
        while not task.done():
            await asyncio.sleep(0.5)
            done = measure() if measure else _downloaded(work)
            await web_download._call(progress, min(done, total), total, progress_args)
    except pyrogram.StopTransmission:
        stopped.append(True)
        task.cancel()
    except Exception as e:
        stopped.append(e)
        task.cancel()


async def download(client: "pyrogram.Client", media, file_size: int, directory: str, file_name: str,
                   progress: Optional[Callable], progress_args: tuple,
                   fallback: Callable[[], Awaitable]) -> Optional[str]:
    """Download a Telegram file through N_m3u8DL-RE and return its path, as ``handle_download`` does.

    ``fallback`` is the direct download, used when anything about this route fails."""
    os.makedirs(directory, exist_ok=True)
    work = tempfile.mkdtemp(prefix=".nre-", dir=directory)
    stopped = []

    try:
        measure = None
        token = None

        if core_transfer.native_bridge_supported(client):
            # the whole bridge in Rust: it serves the playlist and the byte ranges itself, no temp file, no Python
            file_id = FileId.decode(media.file_id)
            mime = getattr(media, "mime_type", None) or "application/octet-stream"
            _, token = await core_transfer.native_register(client, file_id, file_size, file_name, mime, jobs=THREADS)
            source = core_transfer.cbcrypto.bridge_url(token, True, SEGMENT)
            measure = lambda: core_transfer.cbcrypto.bridge_stats(token)["bytes_sent"]
            log.warning("[cbgram] download via N_m3u8DL-RE (native Rust bridge): %.0f MiB, %d threads, %d MiB segments",
                        file_size / MIB, THREADS, SEGMENT // MIB)
        else:
            server = await server_for(client)
            url = server.link(media, name=file_name)
            log.warning("[cbgram] download via N_m3u8DL-RE (Python bridge): %.0f MiB", file_size / MIB)

            source = os.path.join(work, "bridge.m3u8")

            with open(source, "w") as f:
                f.write(playlist(url, file_size))

        task = asyncio.ensure_future(web_download._stream(
            source, work, "bridge", extra=["--binary-merge", "--thread-count", str(THREADS)]
        ))
        watcher = asyncio.ensure_future(
            _watch(work, file_size, progress, progress_args, task, stopped, measure)
        ) if progress else None

        try:
            path = await task
        except asyncio.CancelledError:
            if not stopped:
                raise                         # the caller cancelled us

            path = None
        finally:
            if watcher:
                watcher.cancel()

        if stopped:
            if stopped[0] is True:
                return None

            raise stopped[0]

        if os.path.getsize(path) != file_size:
            raise RuntimeError(f"got {os.path.getsize(path)} bytes instead of {file_size}")

        final = os.path.abspath(os.path.join(directory, file_name))
        os.replace(path, final)

        return final
    except asyncio.CancelledError:
        raise
    except Exception as e:
        if stopped and stopped[0] is not True:
            raise

        log.warning("N_m3u8DL-RE route failed (%s), downloading directly", e)
        shutil.rmtree(work, ignore_errors=True)

        return await fallback()
    finally:
        if token:
            core_transfer.cbcrypto.bridge_remove(token)

        shutil.rmtree(work, ignore_errors=True)
