import asyncio, sys, time, os, hashlib
from common import *
from pyrogram import core_transfer

async def main(size_mib):
    mock, port = start_mock(size_mib)
    try:
        client = make_client(port)
        path = "/tmp/bench/direct.bin"
        size = size_mib * MIB
        with open(path, "wb") as f:
            f.truncate(size); f.flush()
            c0 = cpu_self(); t0 = time.perf_counter()
            ok = await core_transfer.download(client, file_id(), size, f, None, ())
            dt = time.perf_counter() - t0; cpu = cpu_self() - c0
        sha = hashlib.sha256(open(path, "rb").read()).hexdigest()
        print(f"DIRECT  ok={ok} sha_ok={sha == expected_sha(size_mib)}  {size_mib/dt:7.1f} MiB/s  wall={dt:.2f}s  client_cpu={cpu:.2f}s ({cpu/(size_mib/1024):.1f} cpu-s/GiB)")
    finally:
        mock.kill()
asyncio.run(main(int(sys.argv[1])))
