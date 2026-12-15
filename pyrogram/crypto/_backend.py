#  cbgram - crypto backend
#
#  cbgram uses exactly one native crypto implementation: cbcrypto (Rust, AES-NI / ARMv8).
#  There is no fallback. If it is missing or broken, cbgram refuses to start instead of
#  silently running on something else.

import logging
import re

log = logging.getLogger(__name__)

name = "cbcrypto"

# keep in step with the ``cbcrypto>=`` pin in pyproject.toml
MIN_VERSION = (0, 8, 0)


def _parse_version(text) -> tuple:
    """``"0.8.0"`` -> ``(0, 8, 0)``; anything after the numeric part (``rc1``, ``.dev2``) is ignored."""
    parts = []
    for piece in str(text).split(".")[:3]:
        m = re.match(r"\d+", piece)
        if not m:
            break
        parts.append(int(m.group()))
    return tuple(parts + [0] * (3 - len(parts)))

try:
    import cbcrypto as impl
except ImportError as e:  # pragma: no cover
    raise ImportError(
        "cbgram needs the 'cbcrypto' extension (the Rust crypto + transfer core) and it is not installed.\n"
        "cbcrypto is its own repository. Install it from there, e.g.\n"
        "  pip install git+https://github.com/abhiadi23/cbcrypto      (builds it, needs Rust)\n"
        "  pip install cbcrypto-<version>-cp38-abi3-manylinux_2_28_x86_64.whl   (prebuilt, Linux x86-64)\n"
        "  Termux / other:  clone the repo and run ./build.sh"
    ) from e


_found = getattr(impl, "__version__", None)

if not all(hasattr(impl, n) for n in ("download", "upload", "_after_fork")) or (
    _parse_version(_found) < MIN_VERSION if _found else True
):
    raise ImportError(
        f"cbgram needs cbcrypto >= {'.'.join(map(str, MIN_VERSION))}; found {_found or 'an unversioned build'}. "
        "Update it from the cbcrypto repository."
    )


def _self_test() -> None:
    """Known-answer sanity check, so a broken build can never touch a real session."""
    key, iv = bytes(range(32)), bytes(range(32, 64))
    data = bytes(range(256)) * 4
    if impl.ige256_decrypt(impl.ige256_encrypt(data, key, iv), key, iv) != data:
        raise RuntimeError("cbcrypto self-test failed (IGE roundtrip)")
    a, b, sa, sb = bytearray(16), bytearray(16), bytearray(1), bytearray(1)
    ct = impl.ctr256_encrypt(data, key, a, sa)
    if impl.ctr256_decrypt(ct, key, b, sb) != data or a != b or sa != sb:
        raise RuntimeError("cbcrypto self-test failed (CTR roundtrip)")


_self_test()

# Fork safety (a child must not replay its parent's buffered padding randomness) is handled
# inside cbcrypto itself: it registers its own os.register_at_fork hook when it is imported.

log.info("Crypto backend: cbcrypto (%s)", impl.backend())
if not hasattr(impl, "tl_parse"):
    log.info("this cbcrypto build has no native TL codec: TL parsing stays on the Python classes")
