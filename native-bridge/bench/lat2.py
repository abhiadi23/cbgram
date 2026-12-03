import os, re, subprocess, sys, statistics as st
SIZE, REPS, DELAY = sys.argv[1], int(sys.argv[2]), sys.argv[3]
CFG = [("1 conn x 1 in flight",  {"CBGRAM_BRIDGE_CONNS": "1", "CBGRAM_DL_WORKERS_USER": "1"}),
       ("1 conn x 2 in flight",  {"CBGRAM_BRIDGE_CONNS": "1", "CBGRAM_DL_WORKERS_USER": "2"}),
       ("1 conn x 4 in flight",  {"CBGRAM_BRIDGE_CONNS": "1", "CBGRAM_DL_WORKERS_USER": "4"}),
       ("1 conn x 8 in flight",  {"CBGRAM_BRIDGE_CONNS": "1", "CBGRAM_DL_WORKERS_USER": "8"}),
       ("2 conn x 1 in flight",  {"CBGRAM_BRIDGE_CONNS": "2", "CBGRAM_DL_WORKERS_USER": "1"}),
       ("4 conn x 1 in flight",  {"CBGRAM_BRIDGE_CONNS": "4", "CBGRAM_DL_WORKERS_USER": "1"})]
res = {n: [] for n, _ in CFG}
for rep in range(REPS):
    for n, extra in CFG:
        env = dict(os.environ, MOCK_DELAY_MS=DELAY, CBROOT="/tmp/cbgram-main", **extra)
        # one HTTP request for the whole file (seg = file size), one HTTP worker: a single engine job
        p = subprocess.run([sys.executable, "bench_bridge.py", "native", SIZE, SIZE, "1"], env=env, capture_output=True, text=True, timeout=250)
        line = next((l for l in p.stdout.splitlines() if l.startswith("NATIVE")), "")
        m = re.search(r"([\d.]+) MiB/s", line)
        res[n].append(float(m.group(1)) if m and "sha_ok=True" in line else float("nan"))
        print(n, res[n][-1], flush=True)
print(f"\nTrue connection count, mock delay {DELAY} ms, {SIZE} MiB, one job")
for n, v in res.items():
    print(f"{n:24s} median {st.median(v):6.1f} MiB/s   runs {v}")
