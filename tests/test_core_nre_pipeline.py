"""The download route of cbgram: Telegram file -> cbcrypto's native HTTP bridge -> N_m3u8DL-RE -> disk.

There is no direct-download fallback behind it, so these tests drive the REAL N_m3u8DL-RE against the mock
Telegram DC. They are skipped when no N_m3u8DL-RE binary can be found (set N_M3U8DL_RE_PATH).
"""

import asyncio
import errno
import hashlib
import os
import threading
import time

import pytest

import pyrogram
from pyrogram import core_transfer, nre_bridge
from pyrogram.downloader_binary import find_binary
from pyrogram.file_id import FileId, FileType
from types import SimpleNamespace

import cbcrypto

from tests.test_core_transfer import FakeClient, make_dc  # noqa: F401  (make_dc is a fixture)

MB = 1 << 20

try:
    find_binary()
    HAVE_NRE = True
except Exception:
    HAVE_NRE = False

needs_nre = pytest.mark.skipif(
    not HAVE_NRE or not hasattr(cbcrypto, "bridge_url"),
    reason="needs N_m3u8DL-RE (N_M3U8DL_RE_PATH) and cbcrypto >= 0.7",
)


def media_for(data, name="clip.mkv", mime="video/x-matroska", media_id=42):
    fid = FileId(major=2, minor=0, file_type=FileType.DOCUMENT, dc_id=2, media_id=media_id, access_hash=7,
                 file_reference=b"ref").encode()

    return SimpleNamespace(file_id=fid, file_size=len(data), file_name=name, mime_type=mime)


def run_download(client, data, directory, name, progress=None, segment=None, mode="playlist"):
    old = nre_bridge.SEGMENT, nre_bridge.MODE
    nre_bridge.MODE = mode

    if segment:
        nre_bridge.SEGMENT = segment

    try:
        return asyncio.run(nre_bridge.download(
            client, media_for(data, name), len(data), str(directory), name, progress, ()
        ))
    finally:
        nre_bridge.SEGMENT, nre_bridge.MODE = old


def ts_like(n):
    """Bytes for the playlist way: random, but shaped like MPEG-TS (a 0x47 every 188 bytes). N_m3u8DL-RE probes the
    first segment with ffmpeg, and pure random bytes are sometimes taken for a subtitle (then it stops), which
    never happens to the kinds of file that really use that way."""
    b = bytearray(os.urandom(n))
    b[0::188] = b"\x47" * len(b[0::188])

    return bytes(b)


def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


# ------------------------------------------------------------------ routing

def test_only_what_http_cannot_serve_skips_the_route():
    assert nre_bridge.routes(10 * MB, in_memory=False)
    assert not nre_bridge.routes(10 * MB, in_memory=True)       # no file to write
    assert not nre_bridge.routes(0, in_memory=False)            # unknown size: no pieces to cut


def test_there_is_no_fallback_parameter_or_switch():
    import inspect

    assert "fallback" not in inspect.signature(nre_bridge.download).parameters
    assert not hasattr(nre_bridge, "enabled") and not hasattr(nre_bridge, "ENABLE_ENV")


def test_without_the_native_bridge_it_fails_loudly(tmp_path, monkeypatch):
    monkeypatch.setattr(core_transfer, "native_bridge_supported", lambda c: False)

    with pytest.raises(RuntimeError, match="cbcrypto >= 0.8.0"):
        asyncio.run(nre_bridge.download(None, media_for(b"x" * 10), 10, str(tmp_path), "a.bin", None, ()))

    assert os.listdir(tmp_path) == []


# ------------------------------------------------------------------ the stitcher (no N_m3u8DL-RE needed)

def make_segments(d, data, segment, order, ext="ts", width=2):
    os.makedirs(d, exist_ok=True)
    n = -(-len(data) // segment)

    for i in order:
        with open(os.path.join(d, f"{i:0{width}d}.{ext}"), "wb") as f:
            f.write(data[i * segment:(i + 1) * segment])

    return n


def test_stitcher_joins_segments_that_finish_out_of_order(tmp_path):
    data = os.urandom(5 * 1000 + 321)
    seg = 1000
    st = nre_bridge._Stitcher(str(tmp_path / "tmp"), str(tmp_path / "out"), len(data), seg)
    st.open()
    d = tmp_path / "tmp" / "bridge" / "0____"
    make_segments(d, data, seg, [2, 1])                         # 0 is missing: nothing may be appended yet
    assert st.step() == 0 and st.merged == 0
    make_segments(d, data, seg, [0])
    assert st.step() == 3 and st.merged == 3000
    make_segments(d, data, seg, [5, 4, 3])
    assert st.step() == 3
    st.close()
    assert open(tmp_path / "out", "rb").read() == data
    assert os.listdir(d) == []                                  # every merged segment is deleted at once


def test_stitcher_ignores_a_segment_that_is_still_being_written(tmp_path):
    seg = 100
    st = nre_bridge._Stitcher(str(tmp_path / "t"), str(tmp_path / "o"), 200, seg)
    st.open()
    d = tmp_path / "t" / "b" / "0____"
    os.makedirs(d)
    (d / "00.ts.tmp").write_bytes(b"x" * 40)                    # half written, not renamed yet
    assert st.step() == 0
    (d / "00.ts").write_bytes(b"a" * 100)
    (d / "00.ts.tmp").unlink()
    assert st.step() == 1
    st.close()


@pytest.mark.parametrize("ext", ["ts", "m4s", "mp4", "bin"])
def test_stitcher_does_not_care_what_extension_the_program_gives_segments(tmp_path, ext):
    data = os.urandom(2500)
    st = nre_bridge._Stitcher(str(tmp_path / "t"), str(tmp_path / "o"), len(data), 1000)
    st.open()
    make_segments(tmp_path / "t" / "b" / "0____", data, 1000, [0, 1, 2], ext=ext)
    assert st.step() == 3
    st.close()
    assert open(tmp_path / "o", "rb").read() == data


def test_stitcher_with_more_than_a_hundred_segments_and_wider_numbers(tmp_path):
    data = os.urandom(1234)
    seg = 10                                                    # 124 segments: names 000..123
    st = nre_bridge._Stitcher(str(tmp_path / "t"), str(tmp_path / "o"), len(data), seg)
    st.open()
    n = make_segments(tmp_path / "t" / "b" / "0____", data, seg, range(124), width=3)
    assert n == 124 and st.step() == 124
    st.close()
    assert open(tmp_path / "o", "rb").read() == data


def test_stitcher_refuses_a_segment_of_the_wrong_size(tmp_path):
    st = nre_bridge._Stitcher(str(tmp_path / "t"), str(tmp_path / "o"), 200, 100)
    st.open()
    d = tmp_path / "t" / "b" / "0____"
    os.makedirs(d)
    (d / "00.ts").write_bytes(b"a" * 99)

    with pytest.raises(RuntimeError, match="segment 0 has 99 bytes, expected 100"):
        st.step()

    st.close()


def test_stitcher_run_fails_when_segments_are_missing_at_the_end(tmp_path):
    st = nre_bridge._Stitcher(str(tmp_path / "t"), str(tmp_path / "o"), 300, 100)
    st.open()
    d = tmp_path / "t" / "b" / "0____"
    os.makedirs(d)
    (d / "00.ts").write_bytes(b"a" * 100)
    st.closing = True

    with pytest.raises(RuntimeError, match="left 2 of 3 segments"):
        asyncio.run(st.run())

    st.close()


def test_stitcher_works_on_a_kernel_without_copy_file_range(tmp_path, monkeypatch):
    def nope(*a, **k):
        raise OSError(errno.ENOSYS, "not here")

    monkeypatch.setattr(os, "copy_file_range", nope, raising=False)
    data = os.urandom(3 * MB + 17)
    seg = MB
    st = nre_bridge._Stitcher(str(tmp_path / "t"), str(tmp_path / "o"), len(data), seg)
    st.open()
    make_segments(tmp_path / "t" / "b" / "0____", data, seg, range(4))
    assert st.step() == 4
    st.close()
    assert open(tmp_path / "o", "rb").read() == data


def test_stitcher_claims_the_space_up_front(tmp_path):
    st = nre_bridge._Stitcher(str(tmp_path / "t"), str(tmp_path / "o"), 10 * MB, MB)
    st.open()
    assert os.path.getsize(tmp_path / "o") == 10 * MB           # a full disk would have failed here, not at 90%
    st.close()


# ------------------------------------------------------------------ the whole route with the real N_m3u8DL-RE

# every kind of file: the bridge serves bytes and never looks inside, and the name is only a name
NAMES = [
    "movie.mkv", "clip.mp4", "stream.m3u8", "archive.zip", "app.apk", "seg.ts", "frag.m4s", "audio.flac",
    "noextension", "UPPER.MKV", "two.dots.in.name.mp4", "space in name.mkv", "quote'and\"quote.mp4",
    "hash#and?query%25.mkv", "ünïcödé 映画 ファイル.mkv", "a" * 150 + ".mp4", "...", "x.tmp", "00.ts",
]


@needs_nre
@pytest.mark.parametrize("name", NAMES)
def test_every_kind_of_file_comes_out_byte_exact(make_dc, tmp_path, name):
    data = ts_like(6 * MB + 4321)
    path = run_download(FakeClient(make_dc(files={42: data})), data, tmp_path, name, segment=MB)

    assert path == os.path.abspath(tmp_path / name)
    assert sha(path) == hashlib.sha256(data).hexdigest()
    assert os.listdir(tmp_path) == [name]                       # no temp folder, no part file left behind


@needs_nre
@pytest.mark.parametrize("size,segment", [
    (1, MB), (4095, MB), (MB - 1, MB), (MB, MB), (MB + 1, MB), (3 * MB, MB), (5 * MB + 123, 4 * MB),
    (4 * MB, 4 * MB), (4 * MB + 1, 4 * MB), (9 * MB + 999, 4 * MB),
])
def test_sizes_around_every_segment_edge(make_dc, tmp_path, size, segment):
    data = ts_like(size)
    path = run_download(FakeClient(make_dc(files={42: data})), data, tmp_path, "edge.mkv", segment=segment)

    assert os.path.getsize(path) == size and sha(path) == hashlib.sha256(data).hexdigest()


@needs_nre
def test_more_than_a_hundred_segments(make_dc, tmp_path):
    data = ts_like(103 * MB + 5)                              # 104 one-MiB segments: names 000..103
    path = run_download(FakeClient(make_dc(files={42: data})), data, tmp_path, "long.mkv", segment=MB)

    assert sha(path) == hashlib.sha256(data).hexdigest()


@needs_nre
def test_the_disk_holds_about_one_copy_not_two(make_dc, tmp_path):
    data = ts_like(96 * MB)
    peak, stop = [0], [False]

    def tree():
        total = 0

        for root, _, files in os.walk(tmp_path):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(root, f))
                except OSError:
                    pass

        return total

    def sample():
        while not stop[0]:
            peak[0] = max(peak[0], tree())
            time.sleep(0.02)

    t = threading.Thread(target=sample, daemon=True)
    t.start()

    try:
        path = run_download(FakeClient(make_dc(files={42: data})), data, tmp_path, "disk.mkv", segment=4 * MB)
    finally:
        stop[0] = True
        t.join()

    assert sha(path) == hashlib.sha256(data).hexdigest()
    assert peak[0] < 1.4 * len(data), f"peak disk {peak[0] / MB:.0f} MiB for a {len(data) // MB} MiB file"


@needs_nre
def test_progress_only_grows_and_ends_at_the_size(make_dc, tmp_path):
    data = ts_like(48 * MB)
    seen = []

    async def progress(current, total):
        seen.append((current, total))

    path = run_download(FakeClient(make_dc(files={42: data})), data, tmp_path, "p.mkv", progress, segment=4 * MB)

    assert sha(path) == hashlib.sha256(data).hexdigest()
    assert seen and all(t == len(data) for _, t in seen)
    assert [c for c, _ in seen] == sorted(c for c, _ in seen)
    assert seen[-1][0] <= len(data)


@needs_nre
def test_stop_transmission_ends_it_cleanly(make_dc, tmp_path):
    data = ts_like(64 * MB)

    async def progress(current, total):
        raise pyrogram.StopTransmission

    path = run_download(FakeClient(make_dc(files={42: data})), data, tmp_path, "stop.mkv", progress, segment=MB)

    assert path is None
    assert os.listdir(tmp_path) == []                           # nothing left, and N_m3u8DL-RE is gone

    time.sleep(0.3)
    assert not [p for p in os.listdir("/proc") if p.isdigit() and _comm(p).startswith("N_m3u8DL")]


def _comm(pid):
    try:
        return open(f"/proc/{pid}/comm").read().strip()
    except OSError:
        return ""


@needs_nre
def test_a_telegram_error_is_raised_and_nothing_else_is_tried(make_dc, tmp_path):
    data = ts_like(3 * MB)
    client = FakeClient(make_dc(files={42: data}, error=(400, "FILE_REFERENCE_EXPIRED")))

    with pytest.raises(RuntimeError) as e:
        run_download(client, data, tmp_path, "err.mkv", segment=MB)

    assert "FILE_REFERENCE_EXPIRED" in str(e.value)             # the reason Telegram gave is in the message
    assert os.listdir(tmp_path) == []                           # and no file came from anywhere else


@needs_nre
def test_two_downloads_at_once(make_dc, tmp_path):
    data = ts_like(24 * MB + 7)
    client = FakeClient(make_dc(files={42: data}))

    async def both():
        a = nre_bridge.download(client, media_for(data, "a.mkv"), len(data), str(tmp_path / "a"), "a.mkv", None, ())
        b = nre_bridge.download(client, media_for(data, "b.mp4"), len(data), str(tmp_path / "b"), "b.mp4", None, ())

        return await asyncio.gather(a, b)

    old = nre_bridge.SEGMENT, nre_bridge.MODE
    nre_bridge.SEGMENT, nre_bridge.MODE = MB, "playlist"

    try:
        pa, pb = asyncio.run(both())
    finally:
        nre_bridge.SEGMENT, nre_bridge.MODE = old

    assert sha(pa) == sha(pb) == hashlib.sha256(data).hexdigest()


@needs_nre
def test_an_existing_file_is_replaced_and_the_folder_is_created(make_dc, tmp_path):
    data = ts_like(2 * MB + 1)
    target = tmp_path / "new" / "deep"
    os.makedirs(target)
    (target / "again.mkv").write_bytes(b"old")
    path = run_download(FakeClient(make_dc(files={42: data})), data, target, "again.mkv", segment=MB)

    assert sha(path) == hashlib.sha256(data).hexdigest()


# ------------------------------------------------------------------ mode choice

@pytest.mark.parametrize("name,mime,mode", [
    ("movie.mkv", "video/x-matroska", "direct"), ("clip.mp4", "video/mp4", "direct"),
    ("a.zip", "application/zip", "direct"), ("app.apk", "", "direct"), ("noext", "application/octet-stream", "direct"),
    ("live.ts", "video/mp2t", "playlist"), ("x.m2ts", "", "playlist"), ("list.m3u8", "", "playlist"),
    ("a.mpd", "application/dash+xml", "playlist"), ("weird", "application/x-mpegURL", "playlist"),
    ("s.ism", "", "playlist"), ("notes.txt", "text/plain", "direct"), ("data.json", "application/json", "direct"),
    ("subs.srt", "application/x-subrip", "direct"), ("subs.vtt", "text/vtt", "direct"), ("t.csv", "text/csv", "direct"),
    ("page.xml", "application/xml", "direct"), ("log.log", "text/plain", "direct"),
])
def test_files_the_fork_would_sniff_wrongly_take_the_playlist_way(name, mime, mode, monkeypatch):
    monkeypatch.setattr(nre_bridge, "MODE", "auto")
    assert nre_bridge.mode_for(name, mime) == mode


def test_the_mode_can_be_forced(monkeypatch):
    monkeypatch.setattr(nre_bridge, "MODE", "playlist")
    assert nre_bridge.mode_for("a.mkv", "video/x-matroska") == "playlist"
    monkeypatch.setattr(nre_bridge, "MODE", "direct")
    assert nre_bridge.mode_for("a.ts", "video/mp2t") == "direct"


# ------------------------------------------------------------------ direct mode, with a test double of the fork

@pytest.fixture
def fake_fork(tmp_path, monkeypatch):
    """N_M3U8DL_RE_PATH -> tests/fake_nre_direct.py (see its text: a double, not the real program)."""
    import sys

    track = tmp_path / "track"
    track.mkdir()
    wrapper = tmp_path / "fake_nre"
    wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{os.path.join(os.path.dirname(__file__), "fake_nre_direct.py")}" "$@"\n')
    wrapper.chmod(0o755)
    monkeypatch.setenv("N_M3U8DL_RE_PATH", str(wrapper))
    monkeypatch.setenv("FAKE_NRE_TRACK", str(track))

    return track


DIRECT_NAMES = ["movie.mkv", "clip.mp4", "archive.zip", "app.apk", "noextension", "ünï 映画.mkv", "a b#c?d%25.mp4",
                "subs.srt", "subs.vtt", "notes.txt", "data.json", "page.xml"]


@pytest.mark.parametrize("name", DIRECT_NAMES)
def test_direct_mode_every_kind_of_file(make_dc, tmp_path, fake_fork, name):
    data = os.urandom(5 * MB + 777)
    out = tmp_path / "out"
    path = run_download(FakeClient(make_dc(files={42: data})), data, out, name, mode="direct")

    assert path == os.path.abspath(out / name) and sha(path) == hashlib.sha256(data).hexdigest()
    assert os.listdir(out) == [name]


@pytest.mark.parametrize("size", [1, 4095, 2 * MB - 1, 2 * MB, 2 * MB + 1, 7 * MB + 5])
def test_direct_mode_sizes_around_the_block_edge(make_dc, tmp_path, fake_fork, size):
    data = os.urandom(size)
    path = run_download(FakeClient(make_dc(files={42: data})), data, tmp_path / "o", "e.mkv", mode="direct")

    assert os.path.getsize(path) == size and sha(path) == hashlib.sha256(data).hexdigest()


def test_direct_mode_disk_holds_one_copy(make_dc, tmp_path, fake_fork):
    data = os.urandom(48 * MB)
    peak, stop = [0], [False]

    def sample():
        while not stop[0]:
            total = 0

            for root, _, files in os.walk(tmp_path / "o"):
                for f in files:
                    try:
                        total += os.path.getsize(os.path.join(root, f))
                    except OSError:
                        pass

            peak[0] = max(peak[0], total)
            time.sleep(0.02)

    t = threading.Thread(target=sample, daemon=True)
    t.start()

    try:
        path = run_download(FakeClient(make_dc(files={42: data})), data, tmp_path / "o", "d.mkv", mode="direct")
    finally:
        stop[0] = True
        t.join()

    assert sha(path) == hashlib.sha256(data).hexdigest()
    assert peak[0] <= 1.05 * len(data)


def test_direct_mode_stop_and_error(make_dc, tmp_path, fake_fork):
    data = os.urandom(32 * MB)

    async def progress(current, total):
        raise pyrogram.StopTransmission

    assert run_download(FakeClient(make_dc(files={42: data})), data, tmp_path / "s", "s.mkv", progress, mode="direct") is None
    assert os.listdir(tmp_path / "s") == []

    bad = FakeClient(make_dc(files={42: data}, error=(400, "FILE_REFERENCE_EXPIRED")))

    with pytest.raises(RuntimeError) as e:
        run_download(bad, data, tmp_path / "e", "e.mkv", mode="direct")

    assert "FILE_REFERENCE_EXPIRED" in str(e.value) and os.listdir(tmp_path / "e") == []


def test_a_sniffed_kind_in_direct_mode_is_what_the_double_rejects(make_dc, tmp_path, fake_fork):
    """What the real fork would do wrongly with an MPEG-TS file or a playlist-looking text: the auto mode
    never sends them this way (see mode_for); forcing it shows the failure the routing prevents."""
    ts = (b"\x47" + b"\x00" * 187) * 40
    data = ts + os.urandom(1000)

    with pytest.raises(RuntimeError):
        run_download(FakeClient(make_dc(files={42: data})), data, tmp_path / "t", "x.mkv", mode="direct")


M3U8 = b"#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:10\n" + b"".join(
    b"#EXTINF:9.009,\nhttps://cdn.example.com/seg%04d.ts\n" % i for i in range(400)) + b"#EXT-X-ENDLIST\n"
MPD = b'<?xml version="1.0"?>\n<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static"><Period><AdaptationSet>' \
      b'<Representation id="1" bandwidth="1000"><BaseURL>v.mp4</BaseURL></Representation></AdaptationSet></Period></MPD>\n' * 40


@needs_nre
@pytest.mark.parametrize("name,data", [
    ("live.ts", (b"\x47" + b"\x00" * 187) * 4000),
    ("list.m3u8", M3U8), ("playlist.m3u", M3U8), ("manifest.mpd", MPD), ("weird.ism", MPD),
])
def test_auto_mode_saves_playlist_and_ts_files_byte_exact(make_dc, tmp_path, name, data):
    """MPEG-TS and playlist / manifest files, the kinds the fork's sniffing would mistake, through the playlist way
    with the real N_m3u8DL-RE: the bytes come out exactly, the playlist is never followed."""
    path = run_download(FakeClient(make_dc(files={42: data})), data, tmp_path, name, mode="auto", segment=MB)

    assert sha(path) == hashlib.sha256(data).hexdigest()


# ------------------------------------------------------------------ many at once

def rss_of(prefix):
    total = 0

    for p in os.listdir("/proc"):
        if p.isdigit() and _comm(p).startswith(prefix):
            try:
                for line in open(f"/proc/{p}/status"):
                    if line.startswith("VmRSS"):
                        total += int(line.split()[1]) // 1024
            except OSError:
                pass

    return total


def count_running(track):
    return len(os.listdir(track))


def bulk(make_dc, tmp_path, n, mode, track=None, size=lambda i: (6 + i) * MB + i):
    make = ts_like if mode == "playlist" else os.urandom
    files = {100 + i: make(size(i)) for i in range(n)}
    client = FakeClient(make_dc(files=files))
    seen = {"max": 0}
    stop = [False]

    def watch():
        while not stop[0]:
            if track is not None:
                seen["max"] = max(seen["max"], count_running(track))

            time.sleep(0.01)

    t = threading.Thread(target=watch, daemon=True)
    t.start()
    old = nre_bridge.MODE, nre_bridge.SEGMENT
    nre_bridge.MODE, nre_bridge.SEGMENT = mode, MB

    async def go():
        jobs = [nre_bridge.download(client, media_for(files[k], f"f{k}.mkv", media_id=k), len(files[k]),
                                    str(tmp_path / f"d{k}"), f"f{k}.mkv", None, ()) for k in files]

        return await asyncio.gather(*jobs)

    try:
        paths = asyncio.run(go())
    finally:
        stop[0] = True
        t.join()
        nre_bridge.MODE, nre_bridge.SEGMENT = old

    for k, path in zip(files, paths):
        assert sha(path) == hashlib.sha256(files[k]).hexdigest(), f"file {k} came out wrong"

    assert all(os.listdir(tmp_path / f"d{k}") == [f"f{k}.mkv"] for k in files)

    deadline = time.time() + 3                      # the engine slot is given back just after the last byte
    while cbcrypto.bridge_jobs()[0] and time.time() < deadline:
        time.sleep(0.02)

    assert cbcrypto.bridge_jobs()[0] == 0

    return seen["max"]


def test_bulk_direct_mode_12_different_files_at_once(make_dc, tmp_path, fake_fork):
    peak = bulk(make_dc, tmp_path, 12, "direct", track=fake_fork)
    limit = max(cbcrypto.bridge_jobs()[1] // min(nre_bridge.THREADS, core_transfer.DOWNLOAD_POOL), 1)

    assert 1 <= peak <= limit, f"{peak} programs ran at once, the limit is {limit}"


@needs_nre
def test_bulk_playlist_mode_with_the_real_binary_12_files(make_dc, tmp_path):
    import resource

    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
    bulk(make_dc, tmp_path, 12, "playlist")
    grown = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024 - before

    assert grown < 400, f"the process grew by {grown} MiB for 12 files"


def test_the_limit_can_be_set(make_dc, tmp_path, fake_fork, monkeypatch):
    monkeypatch.setattr(nre_bridge, "CONCURRENCY", 1)
    nre_bridge._gates.clear()
    assert bulk(make_dc, tmp_path, 4, "direct", track=fake_fork) == 1


def test_the_playlist_way_without_ffmpeg_fails_up_front_and_clearly(make_dc, tmp_path, monkeypatch):
    monkeypatch.setattr(nre_bridge, "_ffmpeg", lambda: None)
    data = os.urandom(MB)

    with pytest.raises(RuntimeError, match="ffmpeg"):
        run_download(FakeClient(make_dc(files={42: data})), data, tmp_path, "live.ts", mode="auto")

    assert os.listdir(tmp_path) == [] and cbcrypto.bridge_jobs()[0] == 0


def test_direct_mode_never_needs_ffmpeg(make_dc, tmp_path, fake_fork, monkeypatch):
    monkeypatch.setattr(nre_bridge, "_ffmpeg", lambda: None)
    data = os.urandom(3 * MB)
    path = run_download(FakeClient(make_dc(files={42: data})), data, tmp_path / "o", "clip.mkv", mode="auto")

    assert sha(path) == hashlib.sha256(data).hexdigest()


def test_the_small_file_threshold(monkeypatch):
    assert nre_bridge.routes(1000, False)                         # off by default: every file goes through
    monkeypatch.setattr(nre_bridge, "MIN_BYTES", 4 * MB)
    assert not nre_bridge.routes(4 * MB - 1, False) and nre_bridge.routes(4 * MB, False)
    assert not nre_bridge.routes(0, False) and not nre_bridge.routes(9 * MB, True)


# ------------------------------------------------------------------ bulk under trouble

def _bulk_files(n, size):
    return {100 + i: ts_like(size + i) for i in range(n)}


def _run_many(client, files, tmp_path, progress_for=lambda k: None, mode="playlist"):
    old = nre_bridge.MODE, nre_bridge.SEGMENT
    nre_bridge.MODE, nre_bridge.SEGMENT = mode, MB

    async def go():
        return await asyncio.gather(*[
            nre_bridge.download(client, media_for(d, f"f{k}.ts", media_id=k), len(d), str(tmp_path / f"d{k}"),
                                f"f{k}.ts", progress_for(k), ()) for k, d in files.items()
        ])

    try:
        return asyncio.run(go())
    finally:
        nre_bridge.MODE, nre_bridge.SEGMENT = old


def _settled():
    deadline = time.time() + 3

    while cbcrypto.bridge_jobs()[0] and time.time() < deadline:
        time.sleep(0.02)

    return cbcrypto.bridge_jobs()[0] == 0


@needs_nre
def test_bulk_with_a_telegram_flood_wait_in_the_middle(make_dc, tmp_path):
    files = _bulk_files(8, 6 * MB)
    dc = make_dc(files=files, flood_offsets={0, 2 * MB, 4 * MB}, flood_secs=1)
    paths = _run_many(FakeClient(dc), files, tmp_path)

    assert all(sha(p) == hashlib.sha256(files[k]).hexdigest() for k, p in zip(files, paths)) and _settled()


@needs_nre
def test_bulk_with_dropped_connections_and_server_errors(make_dc, tmp_path):
    files = _bulk_files(8, 6 * MB)
    dc = make_dc(files=files, drop_after=5, server_error_offsets={0, 3 * MB})
    paths = _run_many(FakeClient(dc), files, tmp_path)

    assert all(sha(p) == hashlib.sha256(files[k]).hexdigest() for k, p in zip(files, paths)) and _settled()


@needs_nre
def test_bulk_where_half_of_them_are_stopped(make_dc, tmp_path):
    files = _bulk_files(8, 12 * MB)

    def progress_for(k):
        if k % 2:
            async def stop(current, total):
                raise pyrogram.StopTransmission

            return stop

    paths = _run_many(FakeClient(make_dc(files=files)), files, tmp_path, progress_for)

    for k, p in zip(files, paths):
        if k % 2:
            assert p is None and os.listdir(tmp_path / f"d{k}") == []
        else:
            assert sha(p) == hashlib.sha256(files[k]).hexdigest()

    assert _settled()
    time.sleep(0.3)
    assert not [p for p in os.listdir("/proc") if p.isdigit() and _comm(p).startswith("N_m3u8DL")]


@needs_nre
def test_bulk_one_file_failing_does_not_touch_the_others(make_dc, tmp_path):
    files = _bulk_files(6, 4 * MB)
    client = FakeClient(make_dc(files=files))
    old = nre_bridge.MODE, nre_bridge.SEGMENT
    nre_bridge.MODE, nre_bridge.SEGMENT = "playlist", MB
    sizes = {k: len(d) for k, d in files.items()}

    async def go():
        jobs = []

        for k, d in files.items():
            claimed = len(d) + (1000 if k == 102 else 0)      # one file claims a size Telegram cannot deliver
            jobs.append(nre_bridge.download(client, media_for(d, f"f{k}.ts", media_id=k), claimed,
                                            str(tmp_path / f"d{k}"), f"f{k}.ts", None, ()))

        return await asyncio.gather(*jobs, return_exceptions=True)

    try:
        results = asyncio.run(go())
    finally:
        nre_bridge.MODE, nre_bridge.SEGMENT = old

    for k, r in zip(files, results):
        if k == 102:
            assert isinstance(r, Exception)
            assert os.listdir(tmp_path / f"d{k}") == []
        else:
            assert sha(r) == hashlib.sha256(files[k]).hexdigest()

    assert _settled()
