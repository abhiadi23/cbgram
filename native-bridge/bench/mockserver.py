"""Fake Telegram DC in its own process: serves one deterministic file, prints its port."""
import os, sys, random, time
sys.path.insert(0, '/tmp/bench')
from common import make_data
sys.path.insert(0, "/tmp/cbgram-main")
from tests.mock_dc import MockDC


# optional network delay that still allows pipelining: replies are scheduled, not awaited in the read loop
_DELAY = float(os.environ.get("MOCK_DELAY_MS", "0")) / 1000.0
if _DELAY:
    import asyncio
    _orig_reply = MockDC._reply
    _pending = set()
    async def _delayed_reply(self, send, sid, req_msg_id, res, state):
        async def later():
            await asyncio.sleep(_DELAY)
            await _orig_reply(self, send, sid, req_msg_id, res, state)
        t = asyncio.get_running_loop().create_task(later())
        _pending.add(t); t.add_done_callback(_pending.discard)
    MockDC._reply = _delayed_reply

SIZE = int(sys.argv[1]) * 1024 * 1024
AK = bytes(range(256))
data = make_data(int(sys.argv[1]))
dc = MockDC(AK, files={42: data})
dc.start()
print(dc.port, flush=True)
while True:
    time.sleep(3600)
