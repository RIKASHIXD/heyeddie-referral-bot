"""Temp-mail providers.

Boomlify rotates many domains; grabmail, guerrillamail and tsukaisute are
keyless public APIs that were verified live against Eddie sign-up. mail.tm is
kept for manual use only: it now serves a single capped domain (euploading.com)
and rate-limits account creation.
"""

from __future__ import annotations

import asyncio
import html
import json
import random
import re
import secrets
import string
from typing import Any

import httpx

from config import Config
from errors import StoppedError
from tempmail import TempMailError

CODE = re.compile(r"(?<!\d)(\d{6})(?!\d)")


def _local_part(prefix: str = "eddie", length: int = 10) -> str:
    alphabet = string.ascii_lowercase + string.digits
    return prefix + "".join(secrets.choice(alphabet) for _ in range(length))


def _pick_domain(candidates: tuple[str, ...], avoid: set[str]) -> str:
    """Choose a domain, skipping ones already known to be credit-capped."""
    fresh = [d for d in candidates if d.lower() not in avoid]
    pool = fresh or list(candidates)
    return random.choice(pool)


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
        self.avoid_domains: set[str] = set()

    @property
    def domain(self) -> str:
        return self.address.rsplit("@", 1)[-1] if "@" in self.address else ""

    async def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = await self.client.request(method, self.API + path, **kwargs)
        except httpx.HTTPError as exc:
            raise TempMailError(f"boomlify network error: {exc}") from exc
        if response.status_code == 402:
            # The shared free key runs out of credits daily. The pool parks the
            # provider until the reset instead of hammering the API.
            raise TempMailError(
                "boomlify out of credits (402) - daily free reset required"
            )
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


class GuerrillaMail:
    """Keyless GuerrillaMail session API. Fresh address per session."""

    label = "guerrillamail"
    API = "https://api.guerrillamail.com/ajax.php"
    HEADERS = {
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Referer": "https://www.guerrillamail.com/",
    }
    # Guerrilla asks for at most one request per second per session, so the
    # poll loop stays deliberately slow.
    MIN_POLL = 5.0

    def __init__(self, client: httpx.AsyncClient, config: Config):
        self.client = client
        self.config = config
        self.address = ""
        self.password = ""
        self.token = ""
        self.avoid_domains: set[str] = set()

    async def _call(self, func: str, **params: Any) -> dict[str, Any]:
        query = {"f": func, "ip": "127.0.0.1", "agent": "chrome", **params}
        try:
            response = await self.client.get(self.API, params=query, headers=self.HEADERS)
        except httpx.HTTPError as exc:
            raise TempMailError(f"guerrillamail network error: {exc}") from exc
        if response.status_code >= 400:
            raise TempMailError(f"guerrillamail {response.status_code}: {response.text[:160]}")
        try:
            data = response.json()
        except ValueError:
            raise TempMailError("guerrillamail returned non-JSON") from None
        return data if isinstance(data, dict) else {}

    async def create_inbox(self) -> str:
        data = await self._call("get_email_address")
        self.address = str(data.get("email_addr", ""))
        self.token = str(data.get("sid_token", ""))
        if not self.address or not self.token:
            raise TempMailError(f"guerrillamail did not return an inbox: {str(data)[:160]}")
        # GuerrillaMail serves a single domain from this region and Eddie
        # already caps it, so once it is known to be capped, stop using it.
        domain = self.address.rsplit("@", 1)[-1].lower()
        if domain in self.avoid_domains:
            raise TempMailError(f"guerrillamail domain is credit-capped: {domain}")
        return self.address

    async def wait_for_code(
        self,
        timeout: int | None = None,
        interval: float | None = None,
        sender_hint: str = "workos-mail.com",
        cancel: asyncio.Event | None = None,
    ) -> str:
        deadline = asyncio.get_running_loop().time() + (timeout or self.config.code_timeout)
        pause = max(interval or self.config.poll_interval, self.MIN_POLL)
        seen: set[str] = set()
        failures = 0

        while asyncio.get_running_loop().time() < deadline:
            if cancel is not None and cancel.is_set():
                raise StoppedError("stopped while waiting for email code")
            try:
                data = await self._call("check_email", seq=0, sid_token=self.token)
                failures = 0
            except TempMailError:
                failures += 1
                if failures >= 8:
                    raise
                await asyncio.sleep(pause)
                continue

            for message in data.get("list", []) or []:
                mail_id = str(message.get("mail_id", ""))
                if not mail_id or mail_id in seen:
                    continue
                seen.add(mail_id)
                if sender_hint not in json.dumps(message).lower():
                    continue
                body = message.get("mail_excerpt") or ""
                try:
                    full = await self._call(
                        "fetch_email", email_id=mail_id, sid_token=self.token
                    )
                    body = full.get("mail_body") or body
                except TempMailError:
                    pass
                match = CODE.search(str(body))
                if match:
                    return match.group(1)

            await asyncio.sleep(pause)

        raise TempMailError("no six-digit code arrived before the timeout")


class Grabmail:
    """Keyless public API. Three rotating domains, one mailbox per address."""

    label = "grabmail"
    API = "https://grabmail.io/api/v1"
    DOMAINS = ("grabmail.io", "mixozia.com", "linqmail.com")
    MIN_POLL = 3.0

    def __init__(self, client: httpx.AsyncClient, config: Config):
        self.client = client
        self.config = config
        self.address = ""
        self.password = ""
        self.token = ""
        self.avoid_domains: set[str] = set()

    async def _call(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        try:
            response = await self.client.request(method, f"{self.API}/{path}", **kwargs)
        except httpx.HTTPError as exc:
            raise TempMailError(f"grabmail network error: {exc}") from exc
        if response.status_code >= 400:
            raise TempMailError(f"grabmail {response.status_code}: {response.text[:160]}")
        try:
            data = response.json()
        except ValueError:
            raise TempMailError("grabmail returned non-JSON") from None
        return data if isinstance(data, dict) else {}

    async def create_inbox(self) -> str:
        # Grabmail intermittently answers 502/530 for a single domain, so every
        # candidate domain is tried before the provider is considered down.
        domains = [d for d in self.DOMAINS if d.lower() not in self.avoid_domains]
        if not domains:
            domains = list(self.DOMAINS)
        random.shuffle(domains)
        problem = ""
        for domain in domains:
            address = f"{_local_part()}@{domain}"
            try:
                data = await self._call("GET", "mailbox", params={"address": address})
            except TempMailError as exc:
                problem = str(exc)
                continue
            if str(data.get("address", "")).lower() != address.lower():
                problem = f"grabmail did not accept {address}"
                continue
            self.address = address
            return self.address
        raise TempMailError(f"grabmail could not open a mailbox: {problem}")

    async def wait_for_code(
        self,
        timeout: int | None = None,
        interval: float | None = None,
        sender_hint: str = "workos-mail.com",
        cancel: asyncio.Event | None = None,
    ) -> str:
        deadline = asyncio.get_running_loop().time() + (timeout or self.config.code_timeout)
        pause = max(interval or self.config.poll_interval, self.MIN_POLL)
        failures = 0

        while asyncio.get_running_loop().time() < deadline:
            if cancel is not None and cancel.is_set():
                raise StoppedError("stopped while waiting for email code")
            try:
                data = await self._call("GET", "mailbox", params={"address": self.address})
                failures = 0
            except TempMailError:
                failures += 1
                if failures >= 8:
                    raise
                await asyncio.sleep(pause)
                continue

            for message in data.get("messages", []) or []:
                if sender_hint not in json.dumps(message).lower():
                    continue
                match = CODE.search(json.dumps(message))
                if match:
                    return match.group(1)

            await asyncio.sleep(pause)

        raise TempMailError("no six-digit code arrived before the timeout")


class TsukaisuteMail:
    """Keyless public API. Hands out the verification code directly."""

    label = "tsukaisute"
    API = "https://tsukaisutemail.com/api/v1"
    # 60 requests per minute for the whole API, so poll slowly.
    MIN_POLL = 5.0

    def __init__(self, client: httpx.AsyncClient, config: Config):
        self.client = client
        self.config = config
        self.address = ""
        self.password = ""
        self.token = ""
        self.avoid_domains: set[str] = set()

    async def _call(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        try:
            response = await self.client.request(method, f"{self.API}/{path}", **kwargs)
        except httpx.HTTPError as exc:
            raise TempMailError(f"tsukaisute network error: {exc}") from exc
        if response.status_code == 429:
            raise TempMailError("tsukaisute rate limit (429)")
        if response.status_code >= 400:
            raise TempMailError(f"tsukaisute {response.status_code}: {response.text[:160]}")
        try:
            data = response.json()
        except ValueError:
            raise TempMailError("tsukaisute returned non-JSON") from None
        return data if isinstance(data, dict) else {}

    async def create_inbox(self) -> str:
        data = await self._call("POST", "address")
        self.address = str(data.get("address", ""))
        if not self.address or "@" not in self.address:
            raise TempMailError(f"tsukaisute did not return an inbox: {str(data)[:120]}")
        return self.address

    async def wait_for_code(
        self,
        timeout: int | None = None,
        interval: float | None = None,
        sender_hint: str = "workos-mail.com",
        cancel: asyncio.Event | None = None,
    ) -> str:
        deadline = asyncio.get_running_loop().time() + (timeout or self.config.code_timeout)
        pause = max(interval or self.config.poll_interval, self.MIN_POLL)
        failures = 0

        while asyncio.get_running_loop().time() < deadline:
            if cancel is not None and cancel.is_set():
                raise StoppedError("stopped while waiting for email code")
            try:
                data = await self._call("GET", f"inbox/{self.address}")
                failures = 0
            except TempMailError:
                failures += 1
                if failures >= 8:
                    raise
                await asyncio.sleep(pause)
                continue

            for message in data.get("messages", []) or []:
                if sender_hint not in json.dumps(message).lower():
                    continue
                direct = message.get("verification_code")
                if direct:
                    return str(direct).strip()
                match = CODE.search(json.dumps(message))
                if match:
                    return match.group(1)

            await asyncio.sleep(pause)

        raise TempMailError("no six-digit code arrived before the timeout")


# Rotation order. Boomlify appears twice on purpose: it is the only provider
# that hands out a fresh domain per inbox, and Eddie pays the welcome credits
# per domain. GuerrillaMail picks its domain per source IP, so it is worth
# trying: if its domain is already credit-capped the pool parks it.
PROVIDER_ORDER = (
    "boomlify",
    "boomlify",
    "grabmail",
    "tsukaisute",
    "guerrillamail",
    "mailgw",
)


def create_provider(name: str, client: httpx.AsyncClient, config: Config):
    if name == "boomlify":
        return BoomlifyMail(client, config)
    if name == "grabmail":
        return Grabmail(client, config)
    if name == "guerrillamail":
        return GuerrillaMail(client, config)
    if name == "tsukaisute":
        return TsukaisuteMail(client, config)
    if name == "mailtm":
        from tempmail import TempMail

        return TempMail(client, config)
    if name == "mailgw":
        from tempmail import MailGw

        return MailGw(client, config)
    raise TempMailError(f"unknown mail provider: {name}")
