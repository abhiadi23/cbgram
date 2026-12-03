"""Whole pipeline with the REAL N_m3u8DL-RE: nre_bridge.download() against the mock DC."""
import asyncio, hashlib, os, shutil, sys, time
mode, size_mib, seg, thr = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
os.environ["CBGRAM_NRE_SEGMENT_MIB"], os.environ["CBGRAM_NRE_THREADS"] = seg, thr
from common import *
from pyrogram import core_transfer, nre_bridge
from pyrogram.file_id import FileId, FileType

async def main():
    mock, port = start_mock(size_mib)
    out = "/tmp/bench/nre_out"; shutil.rmtree(out, ignore_errors=True)
    try:
        client = make_client(port)
        fid = FileId(major=2, minor=0, file_type=FileType.DOCUMENT, dc_id=2, media_id=42, access_hash=7, file_reference=b"ref").encode()
        size = size_mib * MIB
        media = SimpleNamespace(file_id=fid, file_size=size, file_name="f.bin", mime_type="application/octet-stream")
        if mode == "py":
            core_transfer.native_bridge_supported = lambda c: False
        async def fallback():
            raise RuntimeError("FELL BACK to direct download")
        seen = []
        async def prog(cur, tot): seen.append(cur)
        c0, k0, t0 = cpu_self(), cpu_children(), time.perf_counter()
        path = await nre_bridge.download(client, media, size, out, "f.bin", prog, (), fallback)
        dt = time.perf_counter() - t0
        cs, ck = cpu_self() - c0, cpu_children() - k0
        sha = hashlib.sha256(open(path, "rb").read()).hexdigest()
        left = [f for f in os.listdir(out)]
        print(f"NRE-{mode.upper():6s} seg={seg:>2}MiB thr={thr}  ok={sha == expected_sha(size_mib)}  {size_mib/dt:6.1f} MiB/s  wall={dt:5.2f}s  cpu(python+engine)={cs:.2f}s  cpu(N_m3u8DL-RE)={ck:.2f}s  progress_calls={len(seen)}  leftovers={left}")
    finally:
        mock.kill(); shutil.rmtree(out, ignore_errors=True)
asyncio.run(main())
