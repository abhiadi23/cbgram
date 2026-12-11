#!/usr/bin/env python3
"""TEST DOUBLE for the direct-file mode of N_m3u8DL-RE (github.com/abhiadi23/N-m3u8dl-multi).

It is NOT the real program. It follows what the fork's source does (HTTPUtil.cs, BinaryDownloadManager.cs) so
that cbgram's side of the pipeline (arguments, output file, errors, stop, many at once) can be tested where the
.NET program cannot be built:

* it reads the first bytes of the link and, like the fork, takes MPEG-TS for a live stream and text that opens
  like a playlist for a playlist. The real program then does something else than save the bytes; this double
  fails with exit code 1, so a file that should never have been routed here shows up as a failed test.
* otherwise it downloads 2 MiB blocks with ``Range`` + ``If-Range`` (the ETag of the first answer) on
  ``--thread-count`` threads, writes each block at its offset of ``<save-dir>/<save-name>.part`` and renames it.

Set FAKE_NRE_TRACK=<dir> to get one file there per running instance (to count how many run at once).
"""

import concurrent.futures
import os
import sys
import urllib.request

BLOCK = 2 * 1024 * 1024


def main(argv):
    url, opts = argv[0], {}
    it = iter(argv[1:])

    for a in it:
        if a in ("--save-dir", "--tmp-dir", "--save-name", "--thread-count"):
            opts[a] = next(it)

    save_dir, name, threads = opts["--save-dir"], opts["--save-name"], int(opts.get("--thread-count", 8))
    track = os.environ.get("FAKE_NRE_TRACK")
    mark = os.path.join(track, str(os.getpid())) if track else None

    if mark:
        open(mark, "w").close()

    try:
        return download(url, save_dir, name, threads)
    finally:
        if mark and os.path.exists(mark):
            os.unlink(mark)


def download(url, save_dir, name, threads):
    first = urllib.request.urlopen(url)
    sample = first.read(4096)
    length = int(first.headers["Content-Length"])
    etag = first.headers.get("ETag")
    first.close()

    text = sample.decode("utf-8", "replace").lstrip("\ufeff \r\n\t")

    if len(sample) > 376 and sample[0] == sample[188] == sample[376] == 0x47:
        print("Detected MPEG-TS stream")
        return 1

    if text.startswith("#EXTM3U") or "<MPD" in text or "<SmoothStreamingMedia" in text:
        print("Detected a playlist")
        return 1

    out = os.path.join(save_dir, name)

    if os.path.exists(out):
        print("File already exists, skipping download")
        return 0

    part = out + ".part"
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)

    def block(start):
        end = min(start + BLOCK, length) - 1
        headers = {"Range": f"bytes={start}-{end}", "Accept-Encoding": "identity"}

        if etag:
            headers["If-Range"] = etag

        with urllib.request.urlopen(urllib.request.Request(url, headers=headers)) as r:
            if r.status != 206 or r.headers["Content-Range"] != f"bytes {start}-{end}/{length}":
                raise RuntimeError(f"bad answer {r.status} {r.headers.get('Content-Range')}")

            at = start

            while True:
                data = r.read(256 * 1024)

                if not data:
                    break

                os.pwrite(fd, data, at)
                at += len(data)

        if at != end + 1:
            raise RuntimeError(f"short block {start}: {at - start} bytes")

    try:
        with concurrent.futures.ThreadPoolExecutor(threads) as pool:
            for f in [pool.submit(block, s) for s in range(0, length, BLOCK)]:
                f.result()
    except Exception as e:
        os.close(fd)
        print(f"Download failed: {e}")
        return 1

    os.close(fd)
    os.replace(part, out)
    print("Done")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
