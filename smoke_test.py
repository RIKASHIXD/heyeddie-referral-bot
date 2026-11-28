"""End-to-end smoke test of the shipped modules (no Telegram token needed)."""

import asyncio

import httpx

from config import config
from eddie import EddieSession
from tempmail import TempMail


async def main() -> None:
    async def progress(stage: str) -> None:
        print("  ->", stage)

    async with httpx.AsyncClient(timeout=30, headers={"User-Agent": config.user_agent}) as mail_http:
        mail = TempMail(mail_http, config)
        email = await mail.create_inbox()
        print("email:", email)

        async with httpx.AsyncClient(
            timeout=30,
            headers={"User-Agent": config.user_agent},
            follow_redirects=False,
        ) as eddie_http:
            session = await EddieSession.signup(
                eddie_http,
                email,
                "https://app.heyeddie.ai/invite/ai-md-product",
                mail.wait_for_code,
                config,
                progress,
            )
            print("signed in, balance:", await session.credit_balance())
            result = await session.first_import(config.sample_wav, progress)
            print("import result:", result)
            print("balance after:", await session.credit_balance())

    print("SMOKE OK")


if __name__ == "__main__":
    asyncio.run(main())
