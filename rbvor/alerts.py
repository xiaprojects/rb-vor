"""Alerts to RB-01 over its REST API (amendment A49).

RB-01 (roastbeef `main/managementinterface.go`, `handleAlertPost`) takes

    POST /alert  {"Type": 5, "Title": "...", "Active": true}   -> {"Id": n}
    POST /alert  {"Id": n, "Active": false}                     -> {"Id": n}

A new alert plays its sound and shows its balloon; an update only changes the
list. Type 5 is `EVENT_TYPE_SYSTEM_DANGER_SDR`, "Error on the SDR receiver",
the type RB-01 itself raises for its own SDR faults.

The controller is synchronous and must never wait on the network, so it only
states what it *wants*: `raise_alert(key, title)` / `clear_alert(key)`, both
idempotent. A worker task on the event loop reconciles that with what RB-01
holds -- one raise per condition, one clear when it ends, retried while the
bridge does not answer. A condition that comes and goes while RB-01 is
unreachable therefore costs nothing; one still standing when it comes back is
raised then.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Protocol
from urllib.parse import urlsplit

__all__ = ["AlertPort", "RecordingAlerts", "RestAlerts", "alert_url_for",
           "EVENT_TYPE_SYSTEM_DANGER_SDR", "TITLE_MAX"]

log = logging.getLogger("rbvor.alerts")

#: roastbeef main/alerts.go
EVENT_TYPE_SYSTEM_DANGER_SDR = 5
#: RB-01 cuts longer titles (ALERT_TITLE_MAX_LEN)
TITLE_MAX = 128


class AlertPort(Protocol):
    def raise_alert(self, key: str, title: str) -> None:
        ...

    def clear_alert(self, key: str) -> None:
        ...


def alert_url_for(rest_url: str) -> str:
    """`http://host[:port]/alert` on the host that serves the bridge."""
    u = urlsplit(rest_url)
    return f"{u.scheme}://{u.netloc}/alert"


class RecordingAlerts:
    """For tests and `--dry-run`: records and logs what would be sent."""

    def __init__(self, echo: bool = False):
        self.echo = echo
        self.events: list[tuple[str, str, str]] = []    # (action, key, title)
        self.active: dict[str, str] = {}

    def raise_alert(self, key: str, title: str) -> None:
        if key in self.active:
            return
        self.active[key] = title
        self.events.append(("raise", key, title))
        if self.echo:
            log.warning("alert (dry run) raised: %s", title)

    def clear_alert(self, key: str) -> None:
        title = self.active.pop(key, None)
        if title is None:
            return
        self.events.append(("clear", key, title))
        if self.echo:
            log.info("alert (dry run) cleared: %s", title)


class RestAlerts:
    """POST /alert on RB-01, reconciled by one worker task."""

    def __init__(self, url: str, alert_type: int = EVENT_TYPE_SYSTEM_DANGER_SDR,
                 timeout_s: float = 2.0, retry_s: float = 5.0):
        self.url = url
        self.alert_type = int(alert_type)
        self.timeout_s = timeout_s
        self.retry_s = retry_s
        self._want: dict[str, str | None] = {}   # key -> title while wanted
        self._ids: dict[str, int] = {}           # key -> RB-01 Id while raised
        self._session: Any = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake: asyncio.Event | None = None
        self._task: asyncio.Task | None = None

    # -- controller side (synchronous, never blocks) ------------------------ #

    def raise_alert(self, key: str, title: str) -> None:
        if self._want.get(key) is not None:
            return
        self._want[key] = title[:TITLE_MAX]
        log.warning("alert to RB-01: %s", title)
        self._kick()

    def clear_alert(self, key: str) -> None:
        if self._want.get(key) is None:
            return
        log.info("alert to RB-01 cleared: %s", self._want[key])
        self._want[key] = None
        self._kick()

    def active(self, key: str) -> bool:
        return self._want.get(key) is not None

    @property
    def in_sync(self) -> bool:
        return all((t is not None) == (k in self._ids) for k, t in self._want.items())

    def _kick(self) -> None:
        if self._loop is not None and self._wake is not None:
            self._loop.call_soon_threadsafe(self._wake.set)

    # -- lifecycle ----------------------------------------------------------- #

    async def start(self) -> None:
        import aiohttp
        self._loop = asyncio.get_running_loop()
        self._session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=self.timeout_s))
        self._wake = asyncio.Event()
        if not self.in_sync:
            self._wake.set()
        self._task = asyncio.create_task(self._worker(), name="alerts")

    async def close(self, timeout_s: float = 1.0) -> None:
        """Clear what this daemon raised, then stop. A stopped daemon can no
        longer tell when the condition ends, so it must not leave the alert
        standing for ever; the journal keeps the record."""
        for key in list(self._want):
            self.clear_alert(key)
        if self._task is not None:
            deadline = asyncio.get_running_loop().time() + timeout_s
            while not self.in_sync and asyncio.get_running_loop().time() < deadline:
                await asyncio.sleep(0.02)
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        if self._session is not None:
            await self._session.close()
            self._session = None

    # -- worker -------------------------------------------------------------- #

    async def _worker(self) -> None:
        assert self._wake is not None
        while True:
            await self._wake.wait()
            self._wake.clear()
            while not await self._reconcile():
                try:      # a new want wakes the retry early
                    await asyncio.wait_for(self._wake.wait(), self.retry_s)
                    self._wake.clear()
                except TimeoutError:
                    pass

    async def _reconcile(self) -> bool:
        ok = True
        for key in list(self._want):
            want, have = self._want[key], self._ids.get(key)
            if want is not None and have is None:
                status, answer = await self._post(
                    {"Type": self.alert_type, "Title": want, "Active": True})
                if status == 200 and isinstance(answer, dict) and "Id" in answer:
                    self._ids[key] = int(answer["Id"])
                else:
                    ok = False
            elif want is None and have is not None:
                status, _ = await self._post({"Id": have, "Active": False})
                if status in (200, 404):  # 404: RB-01 restarted or dropped it
                    del self._ids[key]
                else:
                    ok = False
            if self._want.get(key) is None and key not in self._ids:
                self._want.pop(key, None)
        return ok

    async def _post(self, body: dict) -> tuple[int, Any]:
        try:
            async with self._session.post(self.url, json=body) as r:
                try:
                    answer = await r.json(content_type=None)
                except Exception:                   # noqa: BLE001
                    answer = None
                if r.status != 200:
                    log.warning("RB-01 alert POST returned HTTP %d: %s", r.status, answer)
                return r.status, answer
        except Exception as e:                       # noqa: BLE001
            log.warning("RB-01 alert POST failed: %s", e)
            return 0, None
