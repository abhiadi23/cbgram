"""The NATIVE Rust bridge: Python registers the link once, then sits idle; Rust serves every request."""
import asyncio, sys, time, resource
from common import *
from pyrogram import core_transfer

async def main(port, size_mib, jobs):
    client = make_client(port)
    size = size_mib * MIB
    bport, tok = await core_transfer.native_register(client, file_id(), size, "f.bin", "application/octet-stream", jobs=jobs)
    print(bport, tok, flush=True)
    await asyncio.get_running_loop().run_in_executor(None, sys.stdin.readline)
    r = resource.getrusage(resource.RUSAGE_SELF)
    print("CPU", r.ru_utime + r.ru_stime, flush=True)

asyncio.run(main(int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])))
