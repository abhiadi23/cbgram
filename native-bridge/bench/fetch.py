"""Emulates N_m3u8DL-RE: THREADS workers pull SEG-byte ranges over keep-alive HTTP/1.1 and drop them in files."""
import socket, threading, queue, time, os, hashlib

def get_range(sock, host, path, a, b):
    sock.sendall(f"GET {path} HTTP/1.1\r\nHost: {host}\r\nRange: bytes={a}-{b}\r\nConnection: keep-alive\r\n\r\n".encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        d = sock.recv(65536)
        if not d: raise ConnectionError("closed")
        buf += d
    head, rest = buf.split(b"\r\n\r\n", 1)
    status = int(head.split(b" ")[1])
    assert status in (200, 206), head
    n = int([l for l in head.split(b"\r\n") if l.lower().startswith(b"content-length")][0].split(b":")[1])
    chunks = [rest]; got = len(rest)
    while got < n:
        d = sock.recv(1 << 20)
        if not d: raise ConnectionError("closed mid body")
        chunks.append(d); got += len(d)
    return b"".join(chunks)

def pull(port, path, size, seg, threads, outdir):
    q = queue.Queue()
    for i, a in enumerate(range(0, size, seg)):
        q.put((i, a, min(a + seg, size) - 1))
    errs = []
    def worker():
        s = socket.create_connection(("127.0.0.1", port)); s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        while True:
            try: i, a, b = q.get_nowait()
            except queue.Empty: return
            try:
                data = get_range(s, f"127.0.0.1:{port}", path, a, b)
                with open(f"{outdir}/{i:06d}.seg", "wb") as f: f.write(data)
            except Exception as e:
                errs.append(e); return
    ts = [threading.Thread(target=worker) for _ in range(threads)]
    t0 = time.perf_counter()
    [t.start() for t in ts]; [t.join() for t in ts]
    dt = time.perf_counter() - t0
    if errs: raise errs[0]
    # binary merge
    h = hashlib.sha256()
    n = (size + seg - 1) // seg
    for i in range(n):
        h.update(open(f"{outdir}/{i:06d}.seg", "rb").read())
    return dt, h.hexdigest()
