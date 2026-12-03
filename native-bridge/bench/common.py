import asyncio, hashlib, os, random, resource, subprocess, sys, time, socket, threading
sys.path.insert(0, os.environ.get("CBROOT", "/tmp/cbgram-main"))
from types import SimpleNamespace
from tests.test_core_transfer import FakeClient, file_id
AK = bytes(range(256))
MIB = 1 << 20

def start_mock(size_mib):
    p = subprocess.Popen([sys.executable, "/tmp/bench/mockserver.py", str(size_mib)], stdout=subprocess.PIPE, text=True)
    port = int(p.stdout.readline())
    return p, port

def make_client(port):
    import tests.test_core_transfer as t
    t.AK = AK
    dc = SimpleNamespace(salt=0x1122334455667788, port=port)
    return FakeClient(dc)

def make_data(size_mib):
    block = random.Random(7).randbytes(MIB)
    out = bytearray()
    for i in range(size_mib):
        k = (i * 4099) % MIB
        out += block[k:] + block[:k]
    return bytes(out)

def expected_sha(size_mib):
    return hashlib.sha256(make_data(size_mib)).hexdigest()

def cpu_self():
    r = resource.getrusage(resource.RUSAGE_SELF); return r.ru_utime + r.ru_stime
def cpu_children():
    r = resource.getrusage(resource.RUSAGE_CHILDREN); return r.ru_utime + r.ru_stime
