"""Native downloader vs the rangeway/N_m3u8DL-RE pipeline, same file, same account.

    API_ID=... API_HASH=... BOT_TOKEN=... CHAT=-100123 MSG_ID=45 \\
        python bench/bench_pipeline.py [--runs 3] [--idle 600]

Reports per run and per mode: MiB/s, p50/p95 of one-second throughput samples, FloodWaits, and
time to first byte (first progress report; the pipeline's own "first block" time is in the log line).
--idle N sleeps N seconds before each pipeline run to measure a cold start after idling.
"""

import argparse
import asyncio
import logging
import os
import statistics
import tempfile
import time

from pyrogram import Client


class Floods(logging.Handler):
    def __init__(self):
        super().__init__()
        self.count = 0

    def emit(self, record):
        if "FloodWait" in record.getMessage():
            self.count += 1


def pct(values, q):
    values = sorted(values)
    return values[min(len(values) - 1, int(q * len(values)))] if values else 0.0


async def one(app, message, mode, idle):
    os.environ["CBGRAM_PIPELINE"] = "1" if mode == "pipeline" else "0"
    if idle and mode == "pipeline":
        await asyncio.sleep(idle)
    floods = Floods()
    logging.getLogger("pyrogram").addHandler(floods)
    samples, first, last = [], None, (time.perf_counter(), 0)
    t0 = time.perf_counter()

    def progress(cur, total):
        nonlocal first, last
        now = time.perf_counter()
        if first is None and cur > 0:
            first = now - t0
        if now - last[0] >= 1.0:
            samples.append((cur - last[1]) / (now - last[0]) / 1048576)
            last = (now, cur)

    with tempfile.TemporaryDirectory() as d:
        path = await app.download_media(message, file_name=os.path.join(d, "f.bin"), progress=progress)
        took = time.perf_counter() - t0
        size = os.path.getsize(path)
        left = [n for n in os.listdir(d) if n != "f.bin"]
    logging.getLogger("pyrogram").removeHandler(floods)
    return dict(mode=mode, mibs=size / 1048576 / took, p50=statistics.median(samples) if samples else 0,
                p95=pct(samples, 0.95), floods=floods.count, ttfb=first or 0, took=took, leftovers=left)


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--idle", type=int, default=0)
    args = ap.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    app = Client("bench", api_id=int(os.environ["API_ID"]), api_hash=os.environ["API_HASH"],
                 bot_token=os.environ["BOT_TOKEN"], in_memory=True)
    async with app:
        message = await app.get_messages(int(os.environ["CHAT"]), int(os.environ["MSG_ID"]))
        rows = []
        for i in range(args.runs):
            for mode in ("native", "pipeline"):  # interleaved, so a slow hour hits both
                row = await one(app, message, mode, args.idle)
                rows.append(row)
                print(f"run {i + 1} {mode:8} {row['mibs']:6.2f} MiB/s  p50 {row['p50']:6.2f}  p95 {row['p95']:6.2f}  "
                      f"floods {row['floods']}  first byte {row['ttfb']:.2f}s  leftovers {row['leftovers']}")
        print()
        for mode in ("native", "pipeline"):
            mine = [r for r in rows if r["mode"] == mode]
            print(f"{mode:8} mean {statistics.mean(r['mibs'] for r in mine):6.2f} MiB/s  "
                  f"p50 {statistics.median(r['p50'] for r in mine):6.2f}  p95 {statistics.median(r['p95'] for r in mine):6.2f}  "
                  f"floods {sum(r['floods'] for r in mine)}  first byte {statistics.median(r['ttfb'] for r in mine):.2f}s")


if __name__ == "__main__":
    asyncio.run(main())
