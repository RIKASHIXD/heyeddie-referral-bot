"""Temp-mail providers. Boomlify rotates many domains; mail.tm is one capped domain."""

from __future__ import annotations

import asyncio
import html
import re
from typing import Any

import httpx

from config import Config
from errors import StoppedError
from tempmail import TempMailError

CODE = re.compile(r"(?<!\d)(\d{6})(?!\d)")


class BoomlifyMail:
    """Keyless public API with a large rotating domain pool."""

    label = "boomlify"
    API = "https://v1.boomlify.com/api/v1"
    KEY = "api_50900908bd13d4f960e2d7bf405b4a63dd7f9999192d31e0c8fae53985599949"

    def __init__(self, client: httpx.AsyncClient, config: Config):
        self.client = client
        self.config = config
        self.address = ""
        self.password = ""
        self.token = self.KEY
        self.email_id = ""

    @property
    def domain(self) -> str:
        return self.address.rsplit("@", 1)[-1] if "@" in self.address else ""

    async def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = await self.client.request(method, self.API + path, **kwargs)
        except httpx.HTTPError as exc:
            raise TempMailError(f"boomlify network error: {exc}") from exc
        if response.status_code >= 400:
            raise TempMailError(f"boomlify {response.status_code}: {response.text[:200]}")
        try:
            return response.json()
        except ValueError:
            raise TempMailError("boomlify returned non-JSON") from None

    async def create_inbox(self) -> str:
        data = await self._call(
            "POST", "/emails/create", params={"api_key": self.KEY, "time": "1hour"}
        )
        email_data = data.get("email", {}) if isinstance(data, dict) else {}
        self.address = str(email_data.get("address", ""))
        self.email_id = str(email_data.get("id", ""))
        if not self.address or not self.email_id:
            raise TempMailError(f"boomlify did not return an inbox: {str(data)[:200]}")
        return self.address

    async def wait_for_code(
        self,
        timeout: int | None = None,
        interval: float | None = None,
        sender_hint: str = "workos-mail.com",
        cancel: asyncio.Event | None = None,
    ) -> str:
        deadline = asyncio.get_running_loop().time() + (timeout or self.config.code_timeout)
        pause = interval or self.config.poll_interval
        while asyncio.get_running_loop().time() < deadline:
            if cancel is not None and cancel.is_set():
                raise StoppedError("stopped while waiting for email code")
            data = await self._call(
                "GET",
                f"/emails/{self.email_id}/messages",
                headers={"X-API-Key": self.KEY},
            )
            body = html.unescape(str(data))
            if sender_hint in body.lower():
                match = CODE.search(body)
                if match:
                    return match.group(1)
            await asyncio.sleep(pause)
        raise TempMailError("no six-digit code arrived before the timeout")


PROVIDER_ORDER = ("boomlify", "mailtm")


def create_provider(name: str, client: httpx.AsyncClient, config: Config):
    if name == "boomlify":
        return BoomlifyMail(client, config)
    if name == "mailtm":
        from tempmail import TempMail

        return TempMail(client, config)
    raise TempMailError(f"unknown mail provider: {name}")
