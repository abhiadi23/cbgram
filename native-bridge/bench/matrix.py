"""Interleaved benchmark matrix: old vs new builds and variants. Usage: matrix.py ROUND [names...]"""
import json, os, re, shutil, subprocess, sys, time
SO = "/usr/local/lib/python3.12/dist-packages/cbcrypto/cbcrypto.abi3.so"
OLDSO, NEWSO = "/tmp/cbcrypto.orig.so", "/tmp/cbcrypto.v2.so"
OLD, NEW = "/tmp/oldtree", "/tmp/cbgram-main"
SIZE = "128"
CONFIGS = {
 # name: (tree, so, script+args, extra env)
 "direct_OLD":            (OLD, OLDSO, ["bench_direct.py", SIZE], {}),
 "direct_NEW":            (NEW, NEWSO, ["bench_direct.py", SIZE], {}),
 "NRE_OLD_pybridge":      (OLD, OLDSO, ["bench_nre.py", "py", SIZE, "4", "4"], {}),
 "NRE_NEW_pybridge":      (NEW, NEWSO, ["bench_nre.py", "py", SIZE, "4", "4"], {}),
 "NRE_NEW_native":        (NEW, NEWSO, ["bench_nre.py", "native", SIZE, "4", "4"], {}),
 "direct_pool1(1 conn)":  (NEW, NEWSO, ["bench_direct.py", SIZE], {"CBGRAM_DL_POOL_USER": "1"}),
 "direct_pool2":          (NEW, NEWSO, ["bench_direct.py", SIZE], {"CBGRAM_DL_POOL_USER": "2"}),
 "direct_workers2":       (NEW, NEWSO, ["bench_direct.py", SIZE], {"CBGRAM_DL_WORKERS_USER": "2"}),
 "direct_rate36":         (NEW, NEWSO, ["bench_direct.py", SIZE], {"CBGRAM_DL_RATE_USER": "36"}),
 "NRE_native_fastramp":   (NEW, NEWSO, ["bench_nre.py", "native", SIZE, "4", "4"], {"CBGRAM_BRIDGE_RAMP": "1"}),
 "NRE_native_8threads":   (NEW, NEWSO, ["bench_nre.py", "native", SIZE, "16", "8"], {}),
}
rnd = sys.argv[1]
names = sys.argv[2:] or list(CONFIGS)
for n in names:
    tree, so, cmd, extra = CONFIGS[n]
    shutil.copy(so, SO)
    env = dict(os.environ, CBROOT=tree, **extra)
    p = subprocess.run([sys.executable] + cmd, cwd="/tmp/bench", env=env, capture_output=True, text=True, timeout=200)
    line = next((l for l in p.stdout.splitlines() if l.startswith(("DIRECT", "NRE-"))), "")
    m = re.search(r"([\d.]+) MiB/s", line)
    c = re.search(r"(?:client_cpu|cpu\(python\+engine\))=([\d.]+)s", line)
    ok = ("sha_ok=True" in line) or ("ok=True" in line)
    rec = dict(round=rnd, name=n, mibs=float(m.group(1)) if m else None, cpu=float(c.group(1)) if c else None, ok=ok, err=(p.stderr[-200:] if not m else ""))
    open("/tmp/bench/results.jsonl", "a").write(json.dumps(rec) + "\n")
    print(rec["name"], rec["mibs"], rec["cpu"], rec["ok"], rec["err"][:80], flush=True)
shutil.copy(NEWSO, SO)
