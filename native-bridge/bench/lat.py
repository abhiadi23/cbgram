import json, os, re, subprocess, sys, statistics as st
SIZE = sys.argv[1]; REPS = int(sys.argv[2]); DELAY = sys.argv[3]
CFG = [("1 conn x 1 in flight (default workers)", {"CBGRAM_DL_POOL_USER": "1", "CBGRAM_DL_WORKERS_USER": "1"}),
       ("1 conn x 4 in flight (pipelined)",       {"CBGRAM_DL_POOL_USER": "1", "CBGRAM_DL_WORKERS_USER": "4"}),
       ("1 conn x 8 in flight (pipelined)",       {"CBGRAM_DL_POOL_USER": "1", "CBGRAM_DL_WORKERS_USER": "8"}),
       ("2 conn x 1 in flight",                   {"CBGRAM_DL_POOL_USER": "2", "CBGRAM_DL_WORKERS_USER": "1"}),
       ("4 conn x 1 in flight (cbgram default)",  {"CBGRAM_DL_POOL_USER": "4", "CBGRAM_DL_WORKERS_USER": "1"})]
res = {n: [] for n, _ in CFG}
for rep in range(REPS):
    for n, extra in CFG:
        env = dict(os.environ, MOCK_DELAY_MS=DELAY, **extra)
        p = subprocess.run([sys.executable, "bench_direct.py", SIZE], env=env, capture_output=True, text=True, timeout=250)
        line = next((l for l in p.stdout.splitlines() if l.startswith("DIRECT")), "")
        m = re.search(r"([\d.]+) MiB/s", line)
        res[n].append(float(m.group(1)) if m and "sha_ok=True" in line else float("nan"))
        print(n, res[n][-1], flush=True)
print(f"\nmock delay {DELAY} ms, {SIZE} MiB")
for n, v in res.items():
    print(f"{n:42s} median {st.median(v):6.1f} MiB/s   runs {v}")
