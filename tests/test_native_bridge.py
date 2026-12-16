"""The native HTTP bridge of cbcrypto: Telegram files over 127.0.0.1 with no Python in the data path."""

import asyncio
import hashlib
import json
import os
import random
import socket
import subprocess
import sys
import textwrap
import threading
import time

import pytest

import cbcrypto

from pyrogram import core_transfer

from tests.test_core_transfer import FakeClient, file_id, make_dc  # noqa: F401  (make_dc is a fixture)

pytestmark = pytest.mark.skipif(
    not hasattr(cbcrypto, "bridge_url"), reason="needs a cbcrypto with the native bridge (>= 0.7)"
)

MB = 1 << 20
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def register(client, size, name="clip.bin", mime="video/mp4", jobs=4):
    """-> (port, token); the token is made inside Rust."""
    return asyncio.run(core_transfer.native_register(client, file_id(), size, name, mime, jobs=jobs))


def http(port, path, headers=(), method="GET", raw_tail=b""):
    """One request on a fresh connection -> (status, headers dict, body)."""
    s = socket.create_connection(("127.0.0.1", port), timeout=30)
    s.sendall((f"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n" + "".join(f"{h}\r\n" for h in headers)
               + "Connection: close\r\n\r\n").encode() + raw_tail)
    buf = b""
    while True:
        d = s.recv(1 << 20)
        if not d:
            break
        buf += d
    s.close()
    head, _, body = buf.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    hdrs = {k.strip().lower(): v.strip() for k, v in (ln.split(":", 1) for ln in lines[1:])}
    return int(lines[0].split()[1]), hdrs, body


@pytest.fixture
def link(make_dc):
    data = os.urandom(5 * MB + 12345)
    client = FakeClient(make_dc(files={42: data}))
    port, token = register(client, len(data))
    yield port, token, data
    cbcrypto.bridge_remove(token)


# ------------------------------------------------------------------ correctness

def test_a_range_is_byte_exact_even_when_it_starts_and_ends_inside_a_chunk(link):
    port, token, data = link
    a, b = MB + 777, 3 * MB + 4242
    status, h, body = http(port, f"/s/{token}/clip.bin", [f"Range: bytes={a}-{b}"])
    assert status == 206 and body == data[a:b + 1]
    assert h["content-range"] == f"bytes {a}-{b}/{len(data)}" and h["content-length"] == str(b - a + 1)


def test_alignment_fuzz_every_4k_and_1m_edge_gives_exactly_the_right_bytes(link):
    """Telegram reads in 4 KiB steps inside 1 MiB windows; an HTTP range can start and stop anywhere."""
    port, token, data = link
    n = len(data)
    edges = [0, 1, 4095, 4096, 4097, MB - 1, MB, MB + 1, 2 * MB - 4096, n - 4097, n - 2, n - 1]
    cases = [(a, a + ln - 1) for a in edges for ln in (1, 4095, 4096, 4097, MB - 1, MB, MB + 1, 2 * MB + 17) if a + ln <= n]
    rng = random.Random(11)
    for _ in range(40):
        a = rng.randrange(n)
        cases.append((a, min(n - 1, a + rng.randrange(1, 3 * MB))))
    bad = []
    for a, b in cases:
        body = http(port, f"/s/{token}/x", [f"Range: bytes={a}-{b}"])[2]
        if body != data[a:b + 1]:
            bad.append((a, b))
    assert not bad, f"{len(bad)} of {len(cases)} ranges came back wrong, first: {bad[:3]}"


def test_the_whole_file_without_a_range(link):
    port, token, data = link
    status, h, body = http(port, f"/s/{token}/clip.bin")
    assert status == 200 and hashlib.sha256(body).digest() == hashlib.sha256(data).digest()
    assert h["accept-ranges"] == "bytes"


def test_open_ended_and_suffix_ranges(link):
    port, token, data = link
    n = len(data)
    assert http(port, f"/s/{token}/x", ["Range: bytes=%d-" % (n - 1000)])[2] == data[-1000:]
    assert http(port, f"/s/{token}/x", ["Range: bytes=-1000"])[2] == data[-1000:]
    assert http(port, f"/s/{token}/x", [f"Range: bytes=0-{n * 5}"])[2] == data


def test_head_has_the_headers_and_no_body(link):
    port, token, data = link
    status, h, body = http(port, f"/s/{token}/clip.bin", method="HEAD")
    assert status == 200 and body == b"" and h["content-length"] == str(len(data)) and h["content-type"] == "video/mp4"


def test_bad_requests_get_the_right_status(link):
    port, token, data = link
    assert http(port, "/s/nope/x")[0] == 404
    assert http(port, "/other/x")[0] == 404
    assert http(port, f"/s/{token}/x", [f"Range: bytes={len(data)}-"])[0] == 416
    assert http(port, f"/s/{token}/x", ["Range: bytes=9-2"])[0] == 416
    assert http(port, f"/s/{token}/x", method="POST")[0] == 405


# ------------------------------------------------------------------ headers a multi-threaded downloader relies on

def test_the_headers_a_multi_threaded_downloader_checks(link):
    port, token, data = link
    status, h, _ = http(port, f"/s/{token}/clip.bin", ["Range: bytes=0-99"])
    assert status == 206
    assert h["accept-ranges"] == "bytes" and h["content-range"] == f"bytes 0-99/{len(data)}"
    assert h["content-length"] == "100" and h["etag"].startswith('"') and h["content-type"] == "video/mp4"
    assert h["x-content-type-options"] == "nosniff"
    assert "attachment" in h["content-disposition"] and "clip.bin" in h["content-disposition"]


def test_if_range_with_the_etag_keeps_the_range_and_a_stranger_gets_the_whole_file(link):
    port, token, data = link
    etag = http(port, f"/s/{token}/x", method="HEAD")[1]["etag"]
    s1, _, b1 = http(port, f"/s/{token}/x", ["Range: bytes=10-19", f"If-Range: {etag}"])
    assert s1 == 206 and b1 == data[10:20]
    s2, _, b2 = http(port, f"/s/{token}/x", ["Range: bytes=10-19", 'If-Range: "something-else"'])
    assert s2 == 200 and len(b2) == len(data)


def test_a_mime_type_chosen_by_the_sender_cannot_inject_a_header(make_dc):
    data = os.urandom(MB)
    client = FakeClient(make_dc(files={42: data}))
    port, token = register(client, len(data), name="a\r\nX-Name: 1.bin", mime="video/mp4\r\nX-Injected: yes")
    try:
        status, h, _ = http(port, f"/s/{token}/a.bin", ["Range: bytes=0-9"])
        assert status == 206 and "x-injected" not in h and "x-name" not in h
        assert h["content-type"] == "application/octet-stream"
    finally:
        cbcrypto.bridge_remove(token)


# ------------------------------------------------------------------ no duplicate traffic

def test_neighbouring_unaligned_ranges_do_not_fetch_a_chunk_twice(make_dc):
    data = os.urandom(13 * MB + 99)
    client = FakeClient(make_dc(files={42: data}))
    port, token = register(client, len(data))
    try:
        a, step, got, spans = 5, 3_000_000, b"", []
        for _ in range(4):
            b = a + step - 1
            got += http(port, f"/s/{token}/x", [f"Range: bytes={a}-{b}"])[2]
            spans.append((a, b))
            a = b + 1
        assert got == data[5:a]
        st = cbcrypto.bridge_stats(token)
        unique = len({c for a_, b_ in spans for c in range(a_ // MB, b_ // MB + 1)})
        assert st["engine_bytes"] <= unique * MB, st                 # every chunk asked of Telegram once
        assert st["cache_hits"] == 3 and st["cache_bytes"] > 0, st   # the three later ranges reused the boundary chunk
    finally:
        cbcrypto.bridge_remove(token)


def test_a_range_inside_one_chunk_costs_one_chunk(link):
    port, token, _ = link
    http(port, f"/s/{token}/x", ["Range: bytes=100-199"])
    assert cbcrypto.bridge_stats(token)["engine_bytes"] == MB


# ------------------------------------------------------------------ playlist and links

def test_the_playlist_is_served_and_covers_the_file_exactly(link):
    port, token, data = link
    status, h, body = http(port, f"/p/{token}/clip.bin.m3u8?seg={2 * MB}")
    assert status == 200 and "mpegurl" in h["content-type"]
    lines = body.decode().splitlines()
    ranges = [ln.split(":")[1] for ln in lines if ln.startswith("#EXT-X-BYTERANGE")]
    assert ranges[0] == f"{2 * MB}@0"
    pos = 0
    for r in ranges:
        n, at = map(int, r.split("@"))
        assert at == pos
        pos += n
    assert pos == len(data)
    assert {ln for ln in lines if ln.startswith("http")} == {f"http://127.0.0.1:{port}/s/{token}/clip.bin"}


def test_segments_are_chunk_aligned_so_neighbours_never_share_a_chunk(link):
    port, token, _ = link
    body = http(port, f"/p/{token}/f.m3u8?seg=1500000")[2].decode()
    starts = [int(ln.split("@")[1]) for ln in body.splitlines() if ln.startswith("#EXT-X-BYTERANGE")]
    assert all(s % MB == 0 for s in starts)


def test_links_are_made_in_rust_and_the_url_matches(link):
    port, token, _ = link
    assert len(token) == 24 and cbcrypto.bridge_url(token, True, 4 * MB) == f"http://127.0.0.1:{port}/p/{token}/clip.bin.m3u8?seg={4 * MB}"
    assert cbcrypto.bridge_url(token, False) == f"http://127.0.0.1:{port}/s/{token}/clip.bin"


def test_a_removed_link_stops_answering(link):
    port, token, _ = link
    assert http(port, f"/s/{token}/x", ["Range: bytes=0-9"])[0] == 206
    assert cbcrypto.bridge_remove(token) is True
    assert http(port, f"/s/{token}/x", ["Range: bytes=0-9"])[0] == 404
    assert cbcrypto.bridge_remove(token) is False


def test_parallel_segment_requests_on_keep_alive_connections(make_dc):
    """What N_m3u8DL-RE does: several workers, each reusing one connection for many segments."""
    data = os.urandom(12 * MB)
    client = FakeClient(make_dc(files={42: data}))
    port, token = register(client, len(data))
    seg, parts, errs = 2 * MB, {}, []

    def worker(ids):
        try:
            s = socket.create_connection(("127.0.0.1", port), timeout=30)
            for i in ids:
                a, b = i * seg, (i + 1) * seg - 1
                s.sendall(f"GET /s/{token}/f HTTP/1.1\r\nHost: x\r\nRange: bytes={a}-{b}\r\n\r\n".encode())
                buf = b""
                while b"\r\n\r\n" not in buf:
                    buf += s.recv(65536)
                head, rest = buf.split(b"\r\n\r\n", 1)
                n = int([ln for ln in head.split(b"\r\n") if ln.lower().startswith(b"content-length")][0].split(b":")[1])
                while len(rest) < n:
                    rest += s.recv(1 << 20)
                parts[i] = rest
        except Exception as e:  # noqa: BLE001
            errs.append(e)

    ts = [threading.Thread(target=worker, args=([0, 2, 4],)), threading.Thread(target=worker, args=([1, 3, 5],))]
    [t.start() for t in ts]
    [t.join() for t in ts]
    st = cbcrypto.bridge_stats(token)
    cbcrypto.bridge_remove(token)
    assert not errs and b"".join(parts[i] for i in range(6)) == data
    assert st["peak"] >= 2, st      # the counter that proves a client really ran requests in parallel


def test_status_counts_requests_and_bytes(link):
    port, token, _ = link
    http(port, f"/s/{token}/x", ["Range: bytes=0-1048575"])
    requests, sent, err = cbcrypto.bridge_status(token)
    assert requests >= 1 and sent == MB and err is None


# ------------------------------------------------------------------ safety, CPU and memory

def test_it_only_listens_on_loopback():
    with pytest.raises(ValueError):
        cbcrypto.bridge_start("0.0.0.0", 0)
    with pytest.raises(ValueError):
        cbcrypto.bridge_start("not-an-ip", 0)


def _register_raw(token="", chunk_size=MB):
    return cbcrypto.bridge_register(token, "n.bin", "a/b", 10 * MB, "127.0.0.1", 1, bytes(256), bytes(8), 0, b"", b"", chunk_size=chunk_size)


def test_tokens_and_chunk_sizes_are_validated():
    for bad in ("short", "a/b" + "x" * 20, "a b" + "x" * 20, "a?b" + "x" * 20):
        with pytest.raises(ValueError):
            _register_raw(bad)
    for bad_chunk in (3 * 4096, 4096 * 5, 100, MB * 2, 0):       # must be a multiple of 4096 that divides 1 MiB
        with pytest.raises(ValueError):
            _register_raw("", bad_chunk)
    for good_chunk in (4096, 65536, 524288, MB):
        tok = _register_raw("", good_chunk)
        assert len(tok) == 24
        cbcrypto.bridge_remove(tok)


def test_a_head_that_never_ends_is_cut_not_buffered(link):
    port, token, _ = link
    s = socket.create_connection(("127.0.0.1", port), timeout=10)
    s.sendall(b"GET /s/" + b"A" * 400_000)           # 400 KB and no newline
    s.settimeout(10)
    assert s.recv(10) == b""                          # the server closed on us
    s.close()
    assert http(port, f"/s/{token}/x", ["Range: bytes=0-9"])[0] == 206   # and is still serving


def test_clients_that_walk_away_leave_no_job_thread_or_cpu_behind(make_dc):
    data = os.urandom(12 * MB)
    client = FakeClient(make_dc(files={42: data}))
    port, token = register(client, len(data))
    try:
        for i in range(25):
            s = socket.create_connection(("127.0.0.1", port), timeout=30)
            s.sendall(f"GET /s/{token}/x HTTP/1.1\r\nHost: x\r\nRange: bytes={i * 1000}-{i * 1000 + 8 * MB}\r\n\r\n".encode())
            got = 0
            while got < 50_000:
                got += len(s.recv(65536))
            s.close()                                 # gone after 50 KB of an 8 MB answer
        deadline = time.time() + 10
        while time.time() < deadline and (cbcrypto.bridge_jobs()[0] or cbcrypto.bridge_stats(token)["active"]):
            time.sleep(0.1)
        assert cbcrypto.bridge_jobs()[0] == 0 and cbcrypto.bridge_stats(token)["active"] == 0
        c0 = time.process_time()
        time.sleep(2)
        assert time.process_time() - c0 < 0.25        # idle means idle
    finally:
        cbcrypto.bridge_remove(token)


_LIMIT_SCRIPT = r"""
import asyncio, json, os, socket, sys, time
sys.path.insert(0, sys.argv[1])
from types import SimpleNamespace
from tests.test_core_transfer import FakeClient, file_id
import cbcrypto
from pyrogram import core_transfer
dc = SimpleNamespace(salt=int(sys.argv[2]), port=int(sys.argv[3]))
size = int(sys.argv[4])
port, token = asyncio.run(core_transfer.native_register(FakeClient(dc), file_id(), size, "f.bin", "video/mp4", jobs=4))
def rss(): return int([l for l in open("/proc/self/status") if l.startswith("VmRSS:")][0].split()[1]) / 1024
base = rss(); socks = []
for _ in range(10):                                   # ten clients that ask for the whole file and never read
    c = socket.create_connection(("127.0.0.1", port)); c.sendall(f"GET /s/{token}/f.bin HTTP/1.1\r\nHost: x\r\n\r\n".encode()); socks.append(c)
time.sleep(3)
status = []
for c in socks:
    c.settimeout(1.0)
    try: status.append(int(c.recv(12).split()[1]))
    except Exception: status.append(0)
print(json.dumps({"used": cbcrypto.bridge_jobs()[0], "max": cbcrypto.bridge_jobs()[1], "status": status, "rss_growth_mib": rss() - base,
                  "rejected": cbcrypto.bridge_stats(token)["rejected"]}))
"""


def test_a_crowd_of_clients_cannot_eat_the_machine(make_dc):
    """Ten clients that never read: only MAX_JOBS jobs run, the rest are told to retry, memory stays bounded."""
    data = os.urandom(48 * MB)
    dc = make_dc(files={42: data})
    env = dict(os.environ, CBCRYPTO_BRIDGE_MAX_JOBS="3", CBCRYPTO_BRIDGE_JOB_WAIT_MS="400")
    out = subprocess.run([sys.executable, "-c", _LIMIT_SCRIPT, ROOT, str(dc.salt), str(dc.port), str(len(data))],
                         env=env, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-600:]
    r = json.loads(out.stdout.strip().splitlines()[-1])
    assert r["max"] == 3 and r["used"] <= 3, r
    assert r["status"].count(503) >= 6 and r["rejected"] >= 6, r
    assert r["rss_growth_mib"] < 90, r                  # was ~300 MiB for 40 such clients before the limit


def test_an_upstream_failure_before_any_byte_is_a_502_and_is_reported(make_dc):
    client = FakeClient(make_dc(files={42: b"y" * (2 * MB)}, error=(400, "FILE_REFERENCE_EXPIRED")))
    port, token = register(client, 2 * MB)
    try:
        status, _, _ = http(port, f"/s/{token}/x", ["Range: bytes=0-99"])
        assert status == 502
        assert "FILE_REFERENCE_EXPIRED" in (cbcrypto.bridge_status(token)[2] or "")
        # the slot is given back just after the 502 is sent, so wait for it instead of racing it
        deadline = time.time() + 3
        while cbcrypto.bridge_jobs()[0] and time.time() < deadline:
            time.sleep(0.02)
        assert cbcrypto.bridge_jobs()[0] == 0
    finally:
        cbcrypto.bridge_remove(token)


def test_thirty_http_threads_share_four_telegram_connections(make_dc):
    """N_m3u8DL-RE runs 30 threads; they must not turn into 30 Telegram connections (resets), only into 4."""
    seg, n = 2 * MB, 30
    data = os.urandom(seg * n)
    dc = make_dc(files={42: data})
    client = FakeClient(dc)
    port, token = register(client, len(data), jobs=30)
    before = dc.conns                       # registration measures the round trip with probe connections of its own
    parts, errs = {}, []

    def fetch(i):
        try:
            a, b = i * seg, (i + 1) * seg - 1
            status, _, body = http(port, f"/s/{token}/f", [f"Range: bytes={a}-{b}"])
            assert status == 206
            parts[i] = body
        except Exception as e:  # noqa: BLE001
            errs.append(e)

    ts = [threading.Thread(target=fetch, args=(i,)) for i in range(n)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    st = cbcrypto.bridge_stats(token)
    cbcrypto.bridge_remove(token)

    assert not errs, errs
    assert b"".join(parts[i] for i in range(n)) == data
    assert st["peak"] >= 8, st                                  # the client really ran many requests at once
    opened = dc.conns - before
    assert opened <= core_transfer.DOWNLOAD_POOL, f"{opened} Telegram connections for one download"


def test_connections_and_pipeline_depth_are_hard_limited(monkeypatch):
    # depth grows with the round trip (8 near the DC, 16 far away); connections never exceed 4
    for rtt, depth in ((None, 12), (0.02, 8), (0.30, 16)):
        assert core_transfer._adapt_to_distance(12, 0, rtt) == (4, depth)
        assert core_transfer._adapt_to_distance(12, 30, rtt) == (4, 16)    # asking for more is capped at 16
    assert core_transfer._adapt_to_distance(2, 5, 0.30) == (2, 5)          # asking for less is honoured
    monkeypatch.setenv("CBGRAM_DL_POOL_MAX", "50")
    monkeypatch.setenv("CBGRAM_DL_INFLIGHT_MAX", "50")
    assert core_transfer._adapt_to_distance(50, 0, 0.30) == (4, 16)


def test_download_speed_band_is_28_start_to_50_ceiling():
    assert core_transfer.DL_TARGET_START_MIBS == 28.0 and core_transfer.DL_TARGET_MAX_MIBS == 50.0
    assert core_transfer.DL_TARGET_FLOOR_MIBS <= core_transfer.DL_SUSTAIN_MIBS <= core_transfer.DL_TARGET_START_MIBS


def test_segments_are_as_deep_as_a_connection_but_every_connection_gets_work():
    from pyrogram import nre_bridge

    seg = nre_bridge._segment_for
    assert seg(4 * 1024 * MB, 4, 24, MB) == 24 * MB          # big file: one segment fills a connection's depth
    assert seg(40 * MB, 4, 24, MB) == 10 * MB                # smaller file: at least 4 segments for 4 connections
    assert seg(3 * MB, 4, 24, MB) == 4 * MB                  # tiny file: the floor
    assert seg(10 * 1024 * MB, 4, 30, MB) == 30 * MB and seg(10 * 1024 * MB, 4, 90, MB) == 64 * MB
