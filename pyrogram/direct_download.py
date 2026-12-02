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

"""Plain HTTP download for links that are a media file rather than a stream.

The released N_m3u8DL-RE handles HLS, DASH and Smooth Streaming manifests. A link straight to an
mp4 or mkv is not one of those, so cbgram fetches it itself. Standard library only.
"""

import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Dict, NamedTuple, Optional

CHUNK = 1 << 20
SNIFF = 4096

MANIFEST_MARKERS = (b"#EXTM3U", b"<MPD", b"<SmoothStreamingMedia")

MANIFEST_TYPES = ("mpegurl", "dash+xml", "vnd.ms-sstr+xml")

TYPE_EXTENSIONS = {
    "video/mp4": ".mp4", "audio/mp4": ".m4a", "video/x-matroska": ".mkv", "video/webm": ".webm",
    "video/quicktime": ".mov", "video/x-msvideo": ".avi", "video/x-flv": ".flv", "video/mp2t": ".ts",
    "audio/mpeg": ".mp3", "audio/aac": ".aac", "audio/ogg": ".ogg", "video/ogg": ".ogg",
    "audio/flac": ".flac", "audio/x-m4a": ".m4a", "audio/webm": ".weba", "audio/wav": ".wav",
}


class Probe(NamedTuple):
    direct: bool
    extension: Optional[str]
    content_type: str


def detect_extension(head: bytes) -> Optional[str]:
    """The container named by the first bytes of a file, or None."""
    if len(head) >= 12 and head[4:8] == b"ftyp":
        brand = head[8:12]
        return ".mov" if brand.startswith(b"qt") else ".m4a" if brand == b"M4A " else ".mp4"

    if head[:4] == b"\x1a\x45\xdf\xa3":
        return ".webm" if b"webm" in head[:64] else ".mkv"

    if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return ".avi"

    if head[:3] == b"FLV" and head[3:4] == b"\x01":
        return ".flv"

    if head[:4] == b"OggS":
        return ".ogg"

    if head[:4] == b"fLaC":
        return ".flac"

    if head[:3] == b"ID3":
        return ".mp3"

    # MPEG transport stream: a sync byte every 188 bytes
    if len(head) > 376 and head[0] == 0x47 and head[188] == 0x47 and head[376] == 0x47:
        return ".ts"

    return None


def _request(url: str, headers: Optional[Dict[str, str]], extra: Optional[Dict[str, str]] = None):
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (cbgram)"})

    for key, value in {**(headers or {}), **(extra or {})}.items():
        request.add_header(key, value)

    return request


def probe(url: str, headers: Optional[Dict[str, str]] = None, timeout: float = 30) -> Probe:
    """Look at the start of the link to tell a media file from a stream manifest."""
    request = _request(url, headers, {"Range": f"bytes=0-{SNIFF - 1}"})

    with urllib.request.urlopen(request, timeout=timeout) as response:
        content_type = (response.headers.get_content_type() or "").lower()
        head = response.read(SNIFF)

    if head.lstrip(b"\xef\xbb\xbf \r\n\t")[:16].startswith(MANIFEST_MARKERS) or any(m in head[:512] for m in MANIFEST_MARKERS):
        return Probe(False, None, content_type)

    if any(kind in content_type for kind in MANIFEST_TYPES):
        return Probe(False, None, content_type)

    extension = detect_extension(head)

    if extension:
        return Probe(True, extension, content_type)

    if content_type.startswith(("video/", "audio/")):
        return Probe(True, TYPE_EXTENSIONS.get(content_type), content_type)

    return Probe(False, None, content_type)


def parse_speed(text: Optional[str]) -> Optional[float]:
    """``15M`` or ``100K`` as bytes per second (the downloader counts bits)."""
    if not text:
        return None

    found = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([MmKk])\s*", str(text))

    if not found:
        raise ValueError("max_speed must look like 15M or 100K")

    return float(found.group(1)) * (1_000_000 if found.group(2) in "Mm" else 1_000) / 8


def file_name_for(url: str, content_disposition: Optional[str], given: Optional[str], extension: Optional[str]) -> str:
    """A safe file name: never a path, and with an extension that matches the content."""
    name = given

    if not name and content_disposition:
        found = re.search(r"filename\*=(?:UTF-8'')?([^;]+)", content_disposition, re.I) \
                or re.search(r'filename="?([^";]+)"?', content_disposition, re.I)

        if found:
            name = urllib.parse.unquote(found.group(1).strip().strip('"'))

    if not name:
        name = urllib.parse.unquote(os.path.basename(urllib.parse.urlparse(url).path))

    name = os.path.basename(name.replace("\\", "/")).strip().strip(".")
    name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name)[:200] or "video"

    if not os.path.splitext(name)[1] and extension:
        name += extension

    return name


def download(
    url: str,
    directory: str,
    file_name: Optional[str] = None,
    headers: Optional[Dict[str, str]] = None,
    extension: Optional[str] = None,
    max_speed: Optional[str] = None,
    cancel: Optional[threading.Event] = None,
    timeout: float = 60,
    progress: Optional[Callable[[int, int], None]] = None
) -> str:
    """Stream the link into ``directory`` and return the path. Blocking: run it in a thread.

    ``cancel`` is checked between chunks, so setting it stops the transfer within a chunk.
    """
    limit = parse_speed(max_speed)

    try:
        response = urllib.request.urlopen(_request(url, headers), timeout=timeout)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"the server answered HTTP {e.code} {e.reason}") from None

    with response:
        name = file_name_for(url, response.headers.get("Content-Disposition"), file_name, extension)
        path = os.path.join(directory, name)
        started, received = time.monotonic(), 0
        length = response.headers.get("Content-Length")
        total = int(length) if length and length.isdigit() else 0

        with open(path, "wb") as out:
            while True:
                if cancel is not None and cancel.is_set():
                    raise InterruptedError("download cancelled")

                chunk = response.read(CHUNK)

                if not chunk:
                    break

                out.write(chunk)
                received += len(chunk)

                if progress is not None:
                    progress(received, total)

                if limit:
                    ahead = received / limit - (time.monotonic() - started)

                    if ahead > 0:
                        time.sleep(ahead)

        expected = response.headers.get("Content-Length")

        if expected and expected.isdigit() and received < int(expected):
            raise RuntimeError(f"connection closed early: got {received} of {expected} bytes")

    return path
