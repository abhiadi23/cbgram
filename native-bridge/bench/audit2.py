import os, socket, subprocess, sys, time, asyncio
from common import *
from pyrogram import core_transfer
SIZE_MIB = 48
mock, mport = start_mock(SIZE_MIB)

# 1) header injection through the file's mime type (a sender controls it)
async def reg():
    client = make_client(mport)
    return await core_transfer.native_register(client, file_id(), SIZE_MIB * MIB, "a.bin", "video/mp4\r\nX-Injected: yes", "evil" + os.urandom(6).hex(), jobs=4)
import cbcrypto
tok = "evil" + os.urandom(6).hex()
async def reg2():
    client = make_client(mport)
    return await core_transfer.native_register(client, file_id(), SIZE_MIB * MIB, "a.bin", "video/mp4\r\nX-Injected: yes", tok, jobs=4)
port = asyncio.run(reg2())
s = socket.create_connection(("127.0.0.1", port)); s.sendall(f"HEAD /s/{tok}/a.bin HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n".encode())
h = b""
while True:
    d = s.recv(65536)
    if not d: break
    h += d
print("injected header present:", b"\r\nX-Injected: yes" in h)

# 2) memory with many simultaneous readers that do not read (in this process: bridge threads live here)
def rss(): return int([l for l in open("/proc/self/status") if l.startswith("VmRSS:")][0].split()[1]) / 1024
tok2 = "mem" + os.urandom(6).hex()
async def reg3():
    return await core_transfer.native_register(make_client(mport), file_id(), SIZE_MIB * MIB, "a.bin", "video/mp4", tok2, jobs=4)
port2 = asyncio.run(reg3())
base = rss(); socks = []
for i in range(40):
    c = socket.create_connection(("127.0.0.1", port2)); c.sendall(f"GET /s/{tok2}/a.bin HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n".encode()); socks.append(c)
time.sleep(12)
print(f"RSS with 40 non-reading full-file clients: {base:.0f} -> {rss():.0f} MiB (+{rss()-base:.0f})")
print("threads in process:", len(os.listdir("/proc/self/task")))
for c in socks: c.close()
mock.kill()
