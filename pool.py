"""Background inbox pool: works around mail.tm's 1-inbox-per-minute limit."""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Awaitable

import httpx

from config import Config
from errors import StoppedError
from tempmail import TempMail, TempMailError

Progress = Callable[[int, int, str], Awaitable[None]]


class InboxPool:
    """Keeps ready mail.tm inboxes so account workers can run concurrently."""

    def __init__(self, config: Config):
        self.config = config
        self.ready: list[tuple[TempMail, httpx.AsyncClient]] = []
        self.lock = asyncio.Lock()
        self.cancel = asyncio.Event()

    @property
    def size(self) -> int:
        return len(self.ready)

    async def _make_one(self) -> tuple[TempMail, httpx.AsyncClient]:
        while True:
            if self.cancel.is_set():
                raise StoppedError("stopped while preparing inbox pool")
            client = httpx.AsyncClient(
                timeout=30, headers={"User-Agent": self.config.user_agent}
            )
            mailbox = TempMail(client, self.config)
            try:
                address = await mailbox.create_inbox()
                return mailbox, client
            except TempMailError as exc:
                await client.aclose()
                if "429" not in str(exc):
                    raise
                await asyncio.sleep(62)

    async def fill(self, count: int, progress: Progress | None = None) -> None:
        """Ensure at least `count` inboxes are ready (one per 60s from mail.tm)."""
        async with self.lock:
            while len(self.ready) < count:
                mailbox, client = await self._make_one()
                self.ready.append((mailbox, client))
                if progress:
                    await progress(len(self.ready), count, mailbox.address)
                if len(self.ready) < count:
                    await asyncio.sleep(62)

    async def warm_forever(self, target: int) -> None:
        """Idle maintenance: keep the pool topped up between batches."""
        while not self.cancel.is_set():
            if self.size >= target:
                await asyncio.sleep(10)
                continue
            try:
                await self.fill(target)
            except StoppedError:
                return
            except Exception:
                await asyncio.sleep(30)

    def take(self) -> tuple[TempMail, httpx.AsyncClient]:
        if not self.ready:
            raise StoppedError("no prepared inbox available")
        return self.ready.pop()
