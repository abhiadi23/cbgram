"""Audit of the native bridge: alignment fuzz, abort/leak, idle CPU, duplicate fetching."""
import os, random, socket, subprocess, sys, time, hashlib
from common import *
SIZE_MIB = 48
mock, mport = start_mock(SIZE_MIB)
data = make_data(SIZE_MIB); size = len(data)
br = subprocess.Popen([sys.executable, "/tmp/bench/native_server.py", str(mport), str(SIZE_MIB), "4"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
bport, token = br.stdout.readline().split(); bport = int(bport)
def proc_threads(pid): return int([l for l in open(f"/proc/{pid}/status") if l.startswith("Threads:")][0].split()[1])
def proc_cpu(pid):
    f = open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split(); return (int(f[11]) + int(f[12])) / os.sysconf("SC_CLK_TCK")
def req(a, b, close_after=None):
    s = socket.create_connection(("127.0.0.1", bport), timeout=60)
    s.sendall(f"GET /s/{token}/f.bin HTTP/1.1\r\nHost: x\r\nRange: bytes={a}-{b}\r\nConnection: close\r\n\r\n".encode())
    buf = b""
    while True:
        d = s.recv(1 << 20)
        if not d: break
        buf += d
        if close_after and len(buf) >= close_after: break
    s.close()
    return buf.partition(b"\r\n\r\n")[2]
MIB1 = 1 << 20
edges = [0, 1, 4095, 4096, 4097, MIB1 - 1, MIB1, MIB1 + 1, 2 * MIB1 - 4096, size - 4097, size - 2, size - 1]
rng = random.Random(3); cases = []
for a in edges:
    for ln in (1, 4095, 4096, 4097, MIB1 - 1, MIB1, MIB1 + 1, 3 * MIB1 + 17):
        if a + ln <= size: cases.append((a, a + ln - 1))
for _ in range(120):
    a = rng.randrange(size); cases.append((a, min(size - 1, a + rng.randrange(1, 5 * MIB1))))
bad = 0; t0 = time.time()
for a, b in cases:
    if req(a, b) != data[a:b + 1]: bad += 1; print("MISMATCH", a, b)
print(f"alignment fuzz: {len(cases)} ranges, {bad} corrupted, {time.time()-t0:.1f}s")
base_thr, base_cpu = proc_threads(br.pid), proc_cpu(br.pid)
for i in range(40):
    a = rng.randrange(0, size - 10 * MIB1); req(a, a + 9 * MIB1, close_after=100_000)   # client walks away early
time.sleep(1); print(f"after 40 aborted requests: threads {base_thr} -> {proc_threads(br.pid)} (1s later)")
time.sleep(35); print(f"threads 35s later: {proc_threads(br.pid)}")
c0 = proc_cpu(br.pid); time.sleep(5); print(f"idle CPU over 5s: {proc_cpu(br.pid)-c0:.2f}s")
# duplicates: consecutive unaligned ranges 1 MiB + 12345 bytes apart; how much did Telegram traffic exceed what the clients got?
tot = 0; a = 5; n = 0
while a + 3_000_000 < size and n < 10:
    b = a + 3_000_000 - 1; tot += len(req(a, b)); a = b + 1; n += 1
print(f"10 neighbouring unaligned 3 MB ranges: client got {tot/MIB1:.1f} MiB")
br.stdin.write("\n"); br.stdin.flush(); br.kill(); mock.kill()
