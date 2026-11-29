#  Pyrogram - Telegram MTProto API Client Library for Python
#  Copyright (C) 2017-present Dan <https://github.com/delivrance>
#
#  This file is part of Pyrogram.
#
#  Pyrogram is free software: you can redistribute it and/or modify
#  it under the terms of the GNU Lesser General Public License as published
#  by the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  Pyrogram is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU Lesser General Public License for more details.
#
#  You should have received a copy of the GNU Lesser General Public License
#  along with Pyrogram.  If not, see <http://www.gnu.org/licenses/>.

"""cbgram - Elegant, modern and asynchronous Telegram MTProto API framework.

cbgram is a fork of Pyrogram providing support for the latest Telegram features
including Gifts, Stories, Topics, Business Accounts, and more.
"""

__version__ = "3.1.10"
__license__ = "GNU Lesser General Public License v3.0 (LGPL-3.0)"
__copyright__ = "Copyright (C) 2017-present Dan <https://github.com/delivrance>"
__fork__ = "cbgram by abhiadi23 <https://github.com/abhiadi23/cbgram>"
__contributors__ = [
    "SilentDemonSD <https://github.com/SilentDemonSD>",
]


# Opt-in faster event loop: set CBGRAM_UVLOOP=1 (needs `pip install uvloop`; Linux/macOS).
# Falls back silently to asyncio's default loop if uvloop is not available.
import os as _os

if _os.environ.get("CBGRAM_UVLOOP", "").strip().lower() in ("1", "true", "yes", "on"):
    try:
        import asyncio as _asyncio
        import uvloop as _uvloop

        _asyncio.set_event_loop_policy(_uvloop.EventLoopPolicy())
    except Exception:  # not installed / unsupported platform (e.g. Termux)
        pass


class StopTransmission(Exception):
    pass


class StopPropagation(StopAsyncIteration):
    pass


class ContinuePropagation(StopAsyncIteration):
    pass


import logging as _logging

# The library stays silent except for FloodWait lines: everything under "pyrogram" is muted and only
# the transfer logger, which reports flood waits, is left at WARNING.
# Set CBGRAM_LOGS=all to get the library's normal logging back (the test suite does).
if _os.environ.get("CBGRAM_LOGS", "flood") != "all":
    _logging.getLogger(__name__).setLevel(_logging.CRITICAL + 1)
    _logging.getLogger(__name__ + ".core_transfer").setLevel(_logging.WARNING)

from . import raw, types, filters, handlers, enums
from .client import Client
from .methods.utilities.idle import idle
from .methods.utilities.compose import compose
from .methods.rate_limiter import RateLimiter, TokenBucket
