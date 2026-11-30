"""End-to-end smoke test of the shipped modules (no Telegram token needed).

Walks the live provider list until one inbox delivers the Eddie sign-up code,
then completes the first import.
"""

import asyncio

import httpx

from config import config
from eddie import EddieSession
from providers import PROVIDER_ORDER, create_provider


async def try_provider(name: str) -> bool:
    async def progress(stage: str) -> None:
        print("  ->", stage)

    async with httpx.AsyncClient(
        timeout=30, headers={"User-Agent": config.user_agent}
    ) as mail_http:
        mail = create_provider(name, mail_http, config)
        try:
            email = await mail.create_inbox()
        except Exception as exc:  # noqa: BLE001
            print(f"[{name}] inbox failed: {exc}")
            return False
        print(f"[{name}] email:", email)

        async with httpx.AsyncClient(
            timeout=30,
            headers={"User-Agent": config.user_agent},
            follow_redirects=False,
        ) as eddie_http:
            try:
                session = await EddieSession.signup(
                    eddie_http,
                    email,
                    "https://app.heyeddie.ai/invite/ai-md-product",
                    mail.wait_for_code,
                    config,
                    progress,
                )
            except Exception as exc:  # noqa: BLE001
                print(f"[{name}] signup failed: {exc}")
                return False
            print(f"[{name}] balance:", await session.credit_balance())
            result = await session.first_import(config.sample_wav, progress)
            print(f"[{name}] import result:", result)
            print(f"[{name}] balance after:", await session.credit_balance())
    return True


async def main() -> None:
    for name in PROVIDER_ORDER:
        if await try_provider(name):
            print(f"SMOKE OK with provider: {name}")
            return
    print("SMOKE FAILED: no provider could complete a sign-up")


if __name__ == "__main__":
    asyncio.run(main())
