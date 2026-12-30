"""`vorheartbeat`: a number that changes while the receiver is alive (CLAUDE.md A54).

RB-01's bridge keeps the last value of a sender that has died, and forwards only
changes. A healthy VOR can be quiet for seconds, so silence alone cannot tell a dead
receiver from a steady one. This counter can: it changes every `PERIOD_S` while a channel
is selected.

It runs on the same event loop as the sample pump and the state machine, so it stops
when they do. It has its own connection: a beat never uses up the bearing transport's
in-flight limit, and is never part of its payload.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable

log = logging.getLogger("rbvor.heartbeat")

MODULO = 1000


class Heartbeat:
    PERIOD_S = 2.0
    #: A consumer gives up after 6 s, so a failed beat is tried again soon.
    RETRY_S = 0.5
    TIMEOUT_S = 1.0
    POLL_S = 0.1

    def __init__(self, selected: Callable[[], bool], url: str):
        self.selected = selected
        self.url = url
        self.value = 0

    async def _post(self, session) -> bool:
        body = {"vorheartbeat": self.value}
        self.value = (self.value + 1) % MODULO
        try:
            async with session.post(self.url, json=body) as r:
                if r.status < 400:
                    return True
                log.debug("bridge returned HTTP %d for the heartbeat", r.status)
        except Exception as e:                       # noqa: BLE001
            log.debug("heartbeat POST failed: %s", e)
        return False

    async def run(self) -> None:
        import aiohttp
        due = 0.0
        async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self.TIMEOUT_S)) as session:
            while True:
                if not self.selected():
                    due = 0.0                        # the next selection beats at once
                elif time.monotonic() >= due:
                    start = time.monotonic()
                    ok = await self._post(session)
                    due = start + (self.PERIOD_S if ok else self.RETRY_S)
                await asyncio.sleep(self.POLL_S)
