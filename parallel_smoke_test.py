"""Parallel smoke test: pool prepares inboxes, 3 accounts then run concurrently."""

import asyncio

import httpx

from config import config
from eddie import EddieSession
from pool import InboxPool
from store import Store


async def create_one(index: int, pool: InboxPool, store: Store) -> tuple[int, str, str]:
    mail, mail_http, _provider_name = await pool.take()
    eddie_http = httpx.AsyncClient(
        timeout=30,
        headers={"User-Agent": config.user_agent},
        follow_redirects=False,
    )
    email = mail.address
    try:
        print(f"[{index}] starting {email}")
        session = await EddieSession.signup(
            eddie_http,
            email,
            "https://app.heyeddie.ai/invite/ai-md-product",
            mail.wait_for_code,
            config,
            None,
            None,
        )
        result = await session.first_import(config.sample_wav, None, None)
        store.add_account(
            email=email,
            password=mail.password,
            mail_token=mail.token,
            invite_url="test",
            status="imported",
            share_id=result["share_id"],
        )
        print(f"[{index}] done {result['share_id']} balance={await session.credit_balance()}")
        return index, email, result["share_id"]
    finally:
        await mail_http.aclose()
        await eddie_http.aclose()


async def main() -> None:
    store = Store(config.db_path)
    pool = InboxPool(config)

    async def pool_progress(ready: int, total: int, email: str) -> None:
        print(f"pool {ready}/{total} {email}")

    await pool.fill(3, pool_progress)
    semaphore = asyncio.Semaphore(config.parallel_workers)

    async def wrapped(index: int) -> tuple[int, str, str]:
        async with semaphore:
            return await create_one(index, pool, store)

    results = await asyncio.gather(*(wrapped(i + 1) for i in range(3)))
    print("PARALLEL OK", results)


if __name__ == "__main__":
    asyncio.run(main())
