"""Bulk: N files downloaded at the same time through nre_bridge.download() with the real N_m3u8DL-RE."""
import asyncio, hashlib, os, resource, shutil, sys, time
mode, n_files, size_mib = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
os.environ["CBGRAM_NRE_SEGMENT_MIB"], os.environ["CBGRAM_NRE_THREADS"] = "4", "4"
from common import *
from pyrogram import core_transfer, nre_bridge
from pyrogram.file_id import FileId, FileType
import cbcrypto
stats = []
if hasattr(cbcrypto, "bridge_stats"):
    _rm = cbcrypto.bridge_remove
    def rm(t):
        try: stats.append(cbcrypto.bridge_stats(t))
        except Exception: pass
        return _rm(t)
    core_transfer.cbcrypto.bridge_remove = rm
async def main():
    mock, port = start_mock(size_mib)
    out = "/tmp/bench/bulk_out"; shutil.rmtree(out, ignore_errors=True)
    try:
        client = make_client(port)
        fid = FileId(major=2, minor=0, file_type=FileType.DOCUMENT, dc_id=2, media_id=42, access_hash=7, file_reference=b"ref").encode()
        size = size_mib * MIB
        media = SimpleNamespace(file_id=fid, file_size=size, file_name="f.bin", mime_type="video/x-matroska")
        if mode == "py": core_transfer.native_bridge_supported = lambda c: False
        async def fb(): raise RuntimeError("FELL BACK")
        c0, k0, t0 = cpu_self(), cpu_children(), time.perf_counter()
        paths = await asyncio.gather(*[nre_bridge.download(client, media, size, f"{out}/{i}", f"f{i}.mkv", None, (), fb) for i in range(n_files)])
        dt = time.perf_counter() - t0
        want = expected_sha(size_mib)
        ok = all(hashlib.sha256(open(p, "rb").read()).hexdigest() == want for p in paths)
        total = n_files * size_mib
        rs, rc = resource.getrusage(resource.RUSAGE_SELF), resource.getrusage(resource.RUSAGE_CHILDREN)
        print(f"BULK-{mode.upper():6s} {n_files} files x {size_mib} MiB  ok={ok}  {total/dt:6.1f} MiB/s total  wall={dt:5.1f}s  cpu(python+engine)={cpu_self()-c0:.2f}s  cpu(N_m3u8DL-RE)={cpu_children()-k0:.2f}s  peak RSS python={rs.ru_maxrss/1024:.0f} MiB, biggest N_m3u8DL-RE={rc.ru_maxrss/1024:.0f} MiB")
        for s in stats:
            print(f"   link: requests={s['requests']} peak_parallel={s['peak']} sent={s['bytes_sent']/MIB:.0f} MiB asked_of_telegram={s['engine_bytes']/MIB:.0f} MiB cache_hits={s['cache_hits']} rejected={s['rejected']}")
    finally:
        mock.kill(); shutil.rmtree(out, ignore_errors=True)
asyncio.run(main())
