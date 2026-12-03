# Native Rust bridge for N_m3u8DL-RE (hardened, cbcrypto 0.7.0)

Apply the Rust patch to `cbcrypto`, release it, then apply the Python patch to `cbgram`.

```
cd cbcrypto && git apply ../cbcrypto-native-bridge.patch     # also bumps the version to 0.7.0
cd cbgram   && git apply ../cbgram-native-bridge.patch
```

## Getting it onto Heroku (pinned git commit)

`cbgram`'s `pyproject.toml` has `cbcrypto = { git = ... }` under `[tool.uv.sources]`. That line is read by `uv` only.
A plain `pip install git+https://github.com/<you>/cbgram@<commit>` takes `cbcrypto>=0.5.1` from **PyPI**, where the
newest is 0.6.1 (no bridge). So the dyno never sees the new Rust code. To fix it:

1. Commit the cbcrypto changes, then `git tag v0.7.0 && git push --tags`. Your `publish.yml` builds the wheels and
   publishes them to PyPI (it needs your PyPI trusted-publishing setup).
2. In the bot's `requirements.txt` add `cbcrypto>=0.7.0` next to the cbgram line (pinned to the commit that has the
   Python patch), and set `CBGRAM_VIA_N_M3U8DL=1`.
3. Check the logs for `[cbgram] transfer core loaded: cbcrypto 0.7.0` and, per download,
   `[cbgram] download via N_m3u8DL-RE (native Rust bridge)`. No such line = the direct download ran.

## What was wrong, measured on the previous build (and fixed)

| Concern | Before | Now |
|---|---|---|
| 4 KiB / 1 MiB alignment corrupting files | 0 of 198 edge and random ranges wrong | still 0; fuzz is now a test; chunk sizes that do not divide 1 MiB are refused |
| 100% CPU, thread leak | none found (0.00 s idle CPU, threads back to baseline) | still none; accept-loop backs off on errors; aborted jobs are joined off the request thread |
| Duplicate overlapping requests | 24% extra Telegram traffic for neighbouring unaligned ranges | 0%: boundary chunk is cached; counters `engine_bytes` vs `bytes_sent` prove it |
| Bad headers | a file's mime type (sender controlled) could inject headers; no ETag / If-Range | mime sanitised; ETag, If-Range, nosniff; header line capped at 16 KiB |
| Memory with many clients | 40 non-reading clients: +295 MiB, 82 threads (would kill a 512 MiB dyno) | at most 8 jobs (`CBCRYPTO_BRIDGE_MAX_JOBS`), others get 503 Retry-After; 10 such clients: +94 MiB, 3 jobs: +37 MiB |
| N_m3u8DL-RE not multi-threading | not an issue | proven: `peak_parallel=4` on every link in the bulk run |

## Measured (fake Telegram server on loopback, 1 CPU core, real N_m3u8DL-RE 0.6.0)

Single 128 MiB file, 3 interleaved rounds:

| Route | Speed | Python+engine CPU |
|---|---|---|
| Direct download | 26.3 MiB/s | 0.30 s |
| N_m3u8DL-RE via old Python bridge | 24.0 MiB/s (22.7-25.9) | 0.65 s |
| N_m3u8DL-RE via new Rust bridge | 25.5 MiB/s (24.9-25.5) | 0.36 s |

Bulk, 4 files x 48 MiB at once (all byte-exact):

| Route | Total speed | Python+engine CPU | Peak RSS (python) |
|---|---|---|---|
| Old Python bridge | 27.5-27.9 MiB/s | 1.17-1.19 s | 177-187 MiB |
| New Rust bridge | 26.8-27.0 MiB/s | 0.77-0.86 s | 172-175 MiB |

Each native link: 13 requests, 4 in parallel, 48 MiB sent = 48 MiB asked of Telegram, 0 rejected.

With an 80 ms simulated delay, one connection with one request in flight is slow (9.8 MiB/s) and with 4 in
flight reaches the same speed as 4 connections (20.7 vs 20.6): see `bench/lat2.py`.

## Read this before trusting the numbers

- The bridge is **not faster than the direct download**. Every route shares one pacer, which sets the speed.
  It saves CPU and removes the Python hop; it does not raise the ceiling. Only a higher allowed request rate
  raised speed on the fake server (36.5 MiB/s) and that is what provokes FloodWait on real Telegram.
- The fake server has no flood limits. **Nothing here was tested on real Telegram.**
- Refreshing an expired file reference mid-download is not handled (the old route did not either); the failure
  is reported by `cbcrypto.bridge_status(token)`.
- `test_network_failure_is_an_oserror_like_the_python_path` runs for minutes in my sandbox even with the
  original cbcrypto; I excluded it. Everything else passed.

## Tests

Rust: 33 pass. Python: `tests/test_native_bridge.py` 23 pass (alignment fuzz, duplicates, headers, injection,
limits, crowd, abort, bad head, tokens); NRE + web + direct 83 pass with the real binary; core transfer + engine
64 pass. `bench/` has the scripts (`audit*.py`, `crowd.py`, `bulk.py`, `matrix.py`, `lat*.py`).
