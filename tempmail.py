"""mail.tm disposable inbox client: create inbox, read WorkOS code."""

from __future__ import annotations

import asyncio
import re
import string
import secrets
from typing import Any

import httpx

from config import Config
from errors import StoppedError


class TempMailError(Exception):
    pass


class TempMail:
    """One disposable inbox. Uses mail.tm's keyless REST API."""

    label = "mailtm"

    def __init__(self, client: httpx.AsyncClient, config: Config, domain: str | None = None):
        self.client = client
        self.config = config
        self.domain_override = config.mailtm_domain if domain is None else domain
        self.base = config.mailtm_base
        self.address = ""
        self.password = ""
        self.token = ""
        self.inbox_id = ""

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = await self.client.request(method, self.base + path, **kwargs)
        except httpx.HTTPError as exc:
            raise TempMailError(f"mail.tm network error: {exc}") from exc
        if response.status_code >= 400:
            body = response.text[:200]
            raise TempMailError(f"mail.tm {response.status_code} on {path}: {body}")
        if response.status_code == 204:
            return None
        try:
            return response.json()
        except ValueError:
            return response.text

    async def create_inbox(self) -> str:
        domain = self.domain_override
        if not domain:
            data = await self._request("GET", "/domains")
            members = data.get("hydra:member", []) if isinstance(data, dict) else []
            if not members:
                raise TempMailError("mail.tm returned no domains")
            domain = str(members[0].get("domain", "") or "") if isinstance(members[0], dict) else ""
            if not domain:
                raise TempMailError("mail.tm domain entry has no usable domain field")

        alphabet = string.ascii_lowercase + string.digits
        local = "eddie" + "".join(secrets.choice(alphabet) for _ in range(10))
        self.address = f"{local}@{domain}"
        self.password = "E" + "".join(secrets.choice(alphabet + string.ascii_uppercase) for _ in range(15))

        await self._request(
            "POST",
            "/accounts",
            json={"address": self.address, "password": self.password},
        )
        token_data = await self._request(
            "POST",
            "/token",
            json={"address": self.address, "password": self.password},
        )
        self.token = token_data.get("token", "") if isinstance(token_data, dict) else ""
        if not self.token:
            raise TempMailError("mail.tm did not return an access token")
        return self.address

    @property
    def _auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    async def _messages(self) -> list[dict[str, Any]]:
        data = await self._request("GET", "/messages", headers=self._auth)
        if not isinstance(data, dict):
            return []
        return data.get("hydra:member", [])

    async def wait_for_code(
        self,
        timeout: int | None = None,
        interval: float | None = None,
        sender_hint: str = "workos-mail.com",
        cancel: asyncio.Event | None = None,
    ) -> str:
        """Poll until the WorkOS six-digit sign-up code arrives."""
        deadline = asyncio.get_running_loop().time() + (timeout or self.config.code_timeout)
        pause = interval or self.config.poll_interval
        seen: set[str] = set()
        pattern = re.compile(r"(?<!\d)(\d{6})(?!\d)")

        while asyncio.get_running_loop().time() < deadline:
            if cancel is not None and cancel.is_set():
                raise StoppedError("stopped while waiting for email code")
            try:
                messages = await self._messages()
            except TempMailError as exc:
                if "429" in str(exc):
                    await asyncio.sleep(5)
                    continue
                raise

            ordered = sorted(
                messages,
                key=lambda m: str(m.get("createdAt", "")),
                reverse=True,
            )
            for message in ordered[:5]:
                message_id = message.get("id")
                if not message_id or message_id in seen:
                    continue
                seen.add(message_id)
                sender = str(message.get("from", {}).get("address", "")) if isinstance(message.get("from"), dict) else ""
                if sender_hint not in sender:
                    continue
                try:
                    detail = await self._request(
                        "GET", f"/messages/{message_id}", headers=self._auth
                    )
                except TempMailError as exc:
                    if "429" in str(exc):
                        await asyncio.sleep(5)
                        break
                    continue
                if not isinstance(detail, dict):
                    continue
                text = detail.get("text") or detail.get("html") or ""
                match = pattern.search(str(text))
                if match:
                    return match.group(1)

            await asyncio.sleep(pause)

        raise TempMailError("no six-digit code arrived before the timeout")


class MailGw(TempMail):
    """mail.gw - a mail.tm clone running the same API with its own domain pool.

    It refuses connections from some datacenter IP ranges, so it is used as a
    late fallback: if the host is unreachable the pool parks it.
    """

    label = "mailgw"
    API = "https://api.mail.gw"

    def __init__(self, client: httpx.AsyncClient, config: Config):
        # An empty domain forces the API domain lookup instead of the
        # mail.tm-specific override.
        super().__init__(client, config, domain="")
        self.base = self.API
