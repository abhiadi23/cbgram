"""The CURRENT Python bridge (StreamServer, memory mode) in its own process, fed by the mock DC."""
import asyncio, sys, time, resource, secrets
from common import *
from pyrogram.stream_server import StreamServer, _Source

async def main(port, size_mib):
    client = make_client(port)
    srv = StreamServer(client, "127.0.0.1", 0, mode="memory")
    await srv.start()
    bport = srv._server.sockets[0].getsockname()[1]
    size = size_mib * MIB
    src = _Source("k", file_id(), size, "f.bin", "application/octet-stream")
    srv._sources["k"] = src
    token = "tok"
    srv._tokens[token] = (src, time.monotonic() + 3600, False)
    print(bport, token, flush=True)
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(None, sys.stdin.readline)      # parent closes/writes -> report CPU
    r = resource.getrusage(resource.RUSAGE_SELF)
    print("CPU", r.ru_utime + r.ru_stime, flush=True)

asyncio.run(main(int(sys.argv[1]), int(sys.argv[2])))
