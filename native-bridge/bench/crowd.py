import json, os, socket, sys, time, asyncio
from common import *
from pyrogram import core_transfer
import cbcrypto
mock, mport = start_mock(48)
port, token = asyncio.run(core_transfer.native_register(make_client(mport), file_id(), 48 * MIB, "f.bin", "video/mp4", jobs=4))
def rss(): return int([l for l in open("/proc/self/status") if l.startswith("VmRSS:")][0].split()[1]) / 1024
base = rss(); socks = []
for _ in range(10):
    c = socket.create_connection(("127.0.0.1", port)); c.sendall(f"GET /s/{token}/f.bin HTTP/1.1\r\nHost: x\r\n\r\n".encode()); socks.append(c)
time.sleep(4)
st = []
for c in socks:
    c.settimeout(1.0)
    try: st.append(int(c.recv(12).split()[1]))
    except Exception: st.append(0)
print(f"MAX_JOBS={os.environ.get('CBCRYPTO_BRIDGE_MAX_JOBS','8')}: jobs running {cbcrypto.bridge_jobs()[0]}, statuses {st}, RSS +{rss()-base:.0f} MiB, threads {len(os.listdir('/proc/self/task'))}")
mock.kill()
