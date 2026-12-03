import subprocess, sys, time, os, shutil
from common import *
from fetch import pull
kind, size_mib, seg_mib, threads = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
script = {"py": "pybridge_server.py", "native": "native_server.py"}[kind]
mock, mport = start_mock(size_mib)
args = [sys.executable, f"/tmp/bench/{script}", str(mport), str(size_mib)] + ([str(threads)] if kind == "native" else [])
br = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
bport, token = br.stdout.readline().split()
out = "/tmp/bench/segs"; shutil.rmtree(out, ignore_errors=True); os.makedirs(out)
try:
    c0 = cpu_self()
    dt, sha = pull(int(bport), f"/s/{token}/f.bin", size_mib * MIB, seg_mib * MIB, threads, out)
    fetch_cpu = cpu_self() - c0
    br.stdin.write("\n"); br.stdin.flush()
    bridge_cpu = float(br.stdout.readline().split()[1])
    print(f"{kind.upper():7s} seg={seg_mib:>2}MiB thr={threads} sha_ok={sha == expected_sha(size_mib)}  {size_mib/dt:6.1f} MiB/s  wall={dt:5.2f}s  bridge_cpu={bridge_cpu:5.2f}s ({bridge_cpu/(size_mib/1024):4.1f} cpu-s/GiB)")
finally:
    br.kill(); mock.kill(); shutil.rmtree(out, ignore_errors=True)
