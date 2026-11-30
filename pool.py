"""Ready-inbox pool with per-domain credit health tracking."""

from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable

import httpx

from config import Config
from errors import StoppedError
from providers import PROVIDER_ORDER, create_provider
from tempmail import TempMailError

Progress = Callable[[int, int, str], Awaitable[None]]
ReadyInbox = tuple[Any, httpx.AsyncClient, str]

# A provider that keeps failing is parked for the rest of the process so the
# pool stops wasting lanes on it.
MAX_PROVIDER_FAILURES = 4


class InboxPool:
    def __init__(self, config: Config):
        self.config = config
        self.ready: list[ReadyInbox] = []
        self.lock = asyncio.Lock()
        self.cancel = asyncio.Event()
        self.capped_domains: set[str] = set()
        self.disabled: set[str] = set()
        self.failures: dict[str, int] = {}
        self._rotation = 0

    @property
    def size(self) -> int:
        return len(self.ready)

    def mark_capped(self, email: str, provider: str) -> None:
        if "@" in email:
            self.capped_domains.add(email.rsplit("@", 1)[-1].lower())

    def healthy(self) -> list[str]:
        return [name for name in PROVIDER_ORDER if name not in self.disabled]

    def _next_names(self, count: int) -> list[str]:
        """Round-robin over the healthy providers so every one gets used."""
        names = self.healthy()
        if not names:
            raise TempMailError("every mail provider is disabled")
        total = len(names)
        start = self._rotation % total
        picked = [names[(start + offset) % total] for offset in range(count)]
        self._rotation = (start + count) % total
        return picked

    async def _make_one(self, name: str) -> ReadyInbox:
        client = httpx.AsyncClient(
            timeout=30, headers={"User-Agent": self.config.user_agent}
        )
        provider = create_provider(name, client, self.config)
        # Providers that can pick their own domain skip the ones Eddie has
        # already credit-capped.
        provider.avoid_domains = self.capped_domains
        try:
            await provider.create_inbox()
        except Exception:
            await client.aclose()
            raise
        return provider, client, name

    async def fill(self, count: int, progress: Progress | None = None) -> None:
        async with self.lock:
            while len(self.ready) < count:
                if self.cancel.is_set():
                    raise StoppedError("stopped while preparing inbox pool")
                names = self._next_names(count - len(self.ready))
                results = await asyncio.gather(
                    *(self._make_one(name) for name in names),
                    return_exceptions=True,
                )
                for name, result in zip(names, results):
                    if isinstance(result, BaseException):
                        self.failures[name] = self.failures.get(name, 0) + 1
                        if self.failures[name] >= MAX_PROVIDER_FAILURES:
                            self.disabled.add(name)
                        continue
                    self.failures[name] = 0
                    self.ready.append(result)
                    if progress:
                        provider, _, _ = result
                        await progress(len(self.ready), count, provider.address)
                if len(self.ready) < count:
                    await asyncio.sleep(2)

    async def take(self, progress: Progress | None = None) -> ReadyInbox:
        if not self.ready:
            await self.fill(1, progress)
        if not self.ready:
            raise StoppedError("no prepared inbox available")
        return self.ready.pop()

    async def warm_forever(self, target: int) -> None:
        # Stays alive across stop/run cycles: when cancel is set, just waits
        # for it to clear so the pool warms again for the next batch.
        while True:
            if self.cancel.is_set():
                await asyncio.sleep(2)
                continue
            if self.size >= target:
                await asyncio.sleep(10)
                continue
            try:
                await self.fill(target)
            except StoppedError:
                # Cancel flipped mid-fill: pause and re-check next tick.
                await asyncio.sleep(2)
            except Exception:
                await asyncio.sleep(30)
