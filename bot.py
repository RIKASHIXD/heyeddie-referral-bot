"""Telegram bot: designed HTML cards, live progress, parallel account workers."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from functools import partial
from urllib.parse import urlparse

import httpx
from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

import ui
from config import config
from eddie import EddieError, EddieSession
from errors import StoppedError
from pool import InboxPool
from store import Store
from tempmail import TempMailError

_LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").strip().upper()
logging.basicConfig(
    level=getattr(logging, _LOG_LEVEL, logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("eddie-bot")

bot: Bot | None = None


class App:
    def __init__(self, bot: Bot, store: Store):
        self.bot = bot
        self.store = store
        self.pool = InboxPool(config)
        self.link = store.get_setting("referral_link", config.referral_link)
        self.lock = asyncio.Lock()
        self.cancel = asyncio.Event()
        self.running = False

    def allowed(self, user_id: int | None) -> bool:
        if not config.allowed_user_ids:
            return True
        return bool(user_id is not None and user_id in config.allowed_user_ids)


def main_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="run 1", callback_data="run:1"),
                InlineKeyboardButton(text="run 3", callback_data="run:3"),
                InlineKeyboardButton(text="run 10", callback_data="run:10"),
            ],
            [
                InlineKeyboardButton(text="status", callback_data="menu:status"),
                InlineKeyboardButton(text="accounts", callback_data="menu:accounts"),
            ],
            [
                InlineKeyboardButton(text="link", callback_data="menu:link"),
                InlineKeyboardButton(text="help", callback_data="menu:help"),
            ],
        ]
    )


def stop_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="stop batch", callback_data="stop")]]
    )


def link_label(link: str) -> str:
    marker = "/invite/"
    if marker in link:
        return "invite/" + link.split(marker, 1)[1].strip("/")[:24]
    parsed = urlparse(link)
    return (parsed.netloc + parsed.path)[:30] or "no link"


def safe_add(store: Store, **kwargs: object) -> None:
    """DB bookkeeping must never flip a finished account into 'failed'."""
    try:
        store.add_account(**kwargs)  # type: ignore[arg-type]
    except Exception:
        log.exception("database write failed")


class BatchLive:
    """A single Telegram message showing every worker in a batch.

    Sending a card per account triggers Telegram flood-wait on big runs. By
    sending one live card and editing it in-place we keep the total
    message count for a batch to a fixed constant (start + finish) no
    matter how many accounts the user queues.

    Edits are throttled (min interval) so multiple workers updating their
    rows don't hammer Telegram's edit rate limit.
    """

    # Telegram recomputes a per-message edit window after the first few
    # edits; one render per second stays well under it.
    MIN_EDIT_INTERVAL = 1.0

    def __init__(self, chat_id: int, msg_id: int, count: int, workers: int, label: str) -> None:
        self.chat_id = chat_id
        self.msg_id = msg_id
        self.state: dict[str, object] = {
            "count": count,
            "workers": workers,
            "label": label,
            "rows": [
                {
                    "index": i + 1,
                    "status": "queued",
                    "email": "",
                    "detail": "",
                    "share_id": "",
                    "error": "",
                }
                for i in range(count)
            ],
            "pool_ready": 0,
            "pool_total": count,
            "pool_email": "",
        }
        self._lock = asyncio.Lock()
        self._last_render = 0.0

    async def update_pool(self, ready: int, total: int, latest_email: str) -> None:
        async with self._lock:
            self.state["pool_ready"] = ready
            self.state["pool_total"] = total
            self.state["pool_email"] = latest_email
            await self._render_locked()

    async def update_worker(self, index: int, **fields: str) -> None:
        """`index` is 1-based; partial updates are merged into the row."""
        async with self._lock:
            rows = self.state["rows"]  # type: ignore[assignment]
            if not isinstance(rows, list) or not (1 <= index <= len(rows)):
                return
            row = rows[index - 1]
            if isinstance(row, dict):
                row.update(fields)
            await self._render_locked()

    async def flush(self) -> None:
        """Render the final state, ignoring the throttle.

        Called once after every worker has settled so the last update is
        reflected in Telegram even when the throttle would have suppressed
        the last scheduled render.
        """
        async with self._lock:
            try:
                await edit_card(
                    self.chat_id,
                    self.msg_id,
                    ui.live_card(self.state),
                    stop_keyboard(),
                )
                self._last_render = asyncio.get_running_loop().time()
            except Exception as exc:
                log.warning("batch live flush failed: %s", exc)

    async def _render_locked(self) -> None:
        # Caller must hold self._lock.
        loop = asyncio.get_running_loop()
        wait = self.MIN_EDIT_INTERVAL - (loop.time() - self._last_render)
        if wait > 0:
            await asyncio.sleep(wait)
        try:
            await edit_card(
                self.chat_id,
                self.msg_id,
                ui.live_card(self.state),
                stop_keyboard(),
            )
            self._last_render = loop.time()
        except Exception as exc:
            log.warning("batch live edit failed: %s", exc)


async def send_html(chat_id: int, text: str, keyboard: InlineKeyboardMarkup | None = None) -> Message | None:
    if bot is None:
        return None
    return await bot.send_message(
        chat_id,
        text[:4000],
        parse_mode="HTML",
        reply_markup=keyboard,
    )


async def edit_card(chat_id: int, message_id: int, text: str, keyboard: InlineKeyboardMarkup | None = None) -> None:
    if bot is None:
        return
    try:
        await bot.edit_message_text(
            text[:4000],
            chat_id=chat_id,
            message_id=message_id,
            parse_mode="HTML",
            reply_markup=keyboard,
        )
    except TelegramBadRequest as exc:
        # Telegram sometimes raises benign errors when a card was edited
        # in-place to the same content, the source message was deleted, or
        # we raced with another live update. None of them should crash a
        # worker — the next progress tick will continue updating.
        message = str(exc).lower()
        benign = (
            "message is not modified",
            "message to edit not found",
            "message can't be edited",
            "chat not found",
            "message identifier is not specified",
        )
        if any(token in message for token in benign):
            return
        log.warning("edit_message_text failed: %s", exc)


async def run_batch(app: App, chat_id: int, count: int) -> None:
    """Run a batch and edit one Telegram message with all worker progress.

    Sending a card per account triggers Telegram flood-wait when the count
    is high. Instead we send ONE live message, update individual rows as
    workers progress, and finish with a single summary. Total Telegram
    messages is fixed at two (start + finish) regardless of how big the
    batch is.
    """
    log.info("run_batch requested: chat=%s count=%s link=%s", chat_id, count, bool(app.link))
    async with app.lock:
        if app.running:
            await send_html(chat_id, ui.error_card("BUSY", "a batch is already running"))
            return
        if not app.link:
            await send_html(
                chat_id,
                ui.error_card("NO LINK", "set a referral link first with /setlink"),
            )
            return

        app.running = True
        app.cancel.clear()
        app.pool.cancel.clear()
        label = link_label(app.link)

        # One live message for the entire batch — all worker progress lives
        # in this card and is edited in place.
        initial = await send_html(
            chat_id,
            ui.live_card({
                "count": count,
                "workers": config.parallel_workers,
                "label": label,
                "rows": [
                    {
                        "index": i + 1,
                        "status": "queued",
                        "email": "",
                        "detail": "",
                        "share_id": "",
                        "error": "",
                    }
                    for i in range(count)
                ],
                "pool_ready": 0,
                "pool_total": count,
                "pool_email": "",
            }),
            stop_keyboard(),
        )
        if not initial:
            app.running = False
            return
        live = BatchLive(
            chat_id, initial.message_id, count, config.parallel_workers, label
        )

        async def pool_progress(ready: int, total: int, email: str) -> None:
            if app.cancel.is_set():
                raise StoppedError("stopped while preparing inboxes")
            await live.update_pool(ready, total, email)

        try:
            await app.pool.fill(count, pool_progress)
        except StoppedError:
            await live.flush()
            app.running = False
            await send_html(chat_id, ui.stopped_card())
            return

    semaphore = asyncio.Semaphore(config.parallel_workers)

    async def worker(index: int) -> tuple[bool, str, str]:
        async with semaphore:
            await asyncio.sleep(index * config.stagger)
            if app.cancel.is_set():
                raise StoppedError("stopped before start")

            email = ""

            async def progress(text: str) -> None:
                # Mid-flight updates only change the `detail` column. Status
                # transitions (inbox / signed_up / imported / failed /
                # stopped) only happen at well-defined milestones — this
                # keeps the icon-per-row semantics clean and avoids the
                # throttled re-renders flipping back and forth.
                if app.cancel.is_set():
                    raise StoppedError("stopped at checkpoint")
                await live.update_worker(index, detail=text)

            for attempt in range(config.domain_retries):
                mail, mail_http, provider_name = await app.pool.take()
                eddie_http = httpx.AsyncClient(
                    timeout=30,
                    headers={"User-Agent": config.user_agent},
                    follow_redirects=False,
                )
                email = mail.address
                try:
                    await live.update_worker(
                        index, status="inbox", email=email,
                        detail=f"created via {provider_name}",
                    )

                    session = await EddieSession.signup(
                        eddie_http,
                        email,
                        app.link,
                        partial(mail.wait_for_code, cancel=app.cancel),
                        config,
                        progress,
                        app.cancel,
                    )
                    await live.update_worker(
                        index, status="signed_up", email=email,
                        detail="account ready",
                    )

                    # Eddie caps free welcome credits per email domain. A capped
                    # domain gets 0 balance and therefore no referral credit.
                    credit = await session.credit_state()
                    accounts = credit.get("workspaces", []) if isinstance(credit, dict) else []
                    balance = accounts[0].get("balance") if accounts else None
                    notice = credit.get("grantNotice") or {}
                    if not balance or notice.get("reason") == "domain_cap":
                        domain = email.rsplit("@", 1)[-1]
                        app.pool.mark_capped(email, provider_name)
                        await live.update_worker(
                            index,
                            status="domain_capped",
                            email=email,
                            detail=f"{domain} · attempt {attempt + 1}/{config.domain_retries}",
                        )
                        continue

                    share_id = ""
                    note = "account ready"
                    if config.auto_import:
                        result = await session.first_import(
                            config.sample_wav, progress, app.cancel
                        )
                        share_id = result["share_id"]
                        note = "first import complete"

                    safe_add(app.store,
                        email=email,
                        password=mail.password,
                        mail_token=mail.token,
                        invite_url=app.link,
                        status="imported" if config.auto_import else "signed_up",
                        share_id=share_id,
                    )
                    await live.update_worker(
                        index,
                        status="imported",
                        email=email,
                        share_id=share_id,
                        detail=note,
                    )
                    return True, email, share_id
                except StoppedError as exc:
                    note = str(exc)
                    if email:
                        safe_add(app.store,
                            email=email,
                            password=mail.password,
                            mail_token=mail.token,
                            invite_url=app.link,
                            status="stopped",
                            error=note,
                        )
                    await live.update_worker(
                        index, status="stopped", email=email, error=note,
                    )
                    return False, email, note
                except (EddieError, TempMailError, httpx.HTTPError) as exc:
                    note = str(exc)
                    log.exception("account worker failed")
                    if email:
                        safe_add(app.store,
                            email=email,
                            password=mail.password,
                            mail_token=mail.token,
                            invite_url=app.link,
                            status="failed",
                            error=note,
                        )
                    await live.update_worker(
                        index, status="failed", email=email, error=note,
                    )
                    return False, email, note
                finally:
                    await mail_http.aclose()
                    await eddie_http.aclose()

            note = f"no credited domain after {config.domain_retries} attempts"
            await live.update_worker(
                index, status="failed", email=email, error=note,
            )
            return False, email, note

    results = await asyncio.gather(
        *(worker(i + 1) for i in range(count)),
        return_exceptions=True,
    )
    # Force a final render so the last row updates are visible even if the
    # throttle window covered them.
    await live.flush()

    done = 0
    for result in results:
        if isinstance(result, BaseException):
            log.exception("worker raised: %s", result)
            await send_html(chat_id, ui.error_card("WORKER ERROR", str(result)[:200]))
            continue
        if isinstance(result, tuple) and result[0]:
            done += 1
    failed = len(results) - done
    app.running = False
    log.info("run_batch finished: done=%s failed=%s total=%s", done, failed, len(results))
    await send_html(chat_id, ui.finished_card(done, failed))


def build_dispatcher(app: App) -> Dispatcher:
    dp = Dispatcher()

    async def show_start(chat_id: int) -> None:
        await send_html(
            chat_id,
            ui.welcome(app.link, app.store.counts(), config.parallel_workers, app.running),
            main_keyboard(),
        )

    async def show_status(chat_id: int) -> None:
        await send_html(
            chat_id,
            ui.status_card(app.store.counts(), app.running, config.parallel_workers),
            main_keyboard(),
        )

    async def show_accounts(chat_id: int) -> None:
        await send_html(chat_id, ui.accounts_card(app.store.recent(10)), main_keyboard())

    async def show_link(chat_id: int) -> None:
        await send_html(
            chat_id,
            ui.link_card(app.link or "not set", saved=False),
            main_keyboard(),
        )

    async def show_help(chat_id: int) -> None:
        await send_html(chat_id, ui.help_card(config.parallel_workers), main_keyboard())

    @dp.message(CommandStart())
    async def cmd_start(message: Message) -> None:
        if app.allowed(message.from_user.id if message.from_user else None):
            await show_start(message.chat.id)

    @dp.message(Command("help"))
    async def cmd_help(message: Message) -> None:
        if app.allowed(message.from_user.id if message.from_user else None):
            await show_help(message.chat.id)

    @dp.message(Command("status"))
    async def cmd_status(message: Message) -> None:
        if app.allowed(message.from_user.id if message.from_user else None):
            await show_status(message.chat.id)

    @dp.message(Command("accounts"))
    async def cmd_accounts(message: Message) -> None:
        if app.allowed(message.from_user.id if message.from_user else None):
            await show_accounts(message.chat.id)

    @dp.message(Command("link"))
    async def cmd_link(message: Message) -> None:
        if app.allowed(message.from_user.id if message.from_user else None):
            await show_link(message.chat.id)

    @dp.message(Command("setlink"))
    async def cmd_setlink(message: Message) -> None:
        if not app.allowed(message.from_user.id if message.from_user else None):
            return
        parts = (message.text or "").split(maxsplit=1)
        if len(parts) < 2:
            await send_html(
                message.chat.id,
                ui.error_card("BAD LINK", "usage: /setlink https://app.heyeddie.ai/invite/…"),
            )
            return
        if "heyeddie.ai" not in parts[1]:
            await send_html(
                message.chat.id,
                ui.error_card("BAD LINK", "link must reference https://…heyeddie.ai"),
            )
            return
        app.link = parts[1].strip().rstrip(".,")
        app.store.set_setting("referral_link", app.link)
        await send_html(message.chat.id, ui.link_card(app.link), main_keyboard())

    @dp.message(Command("stop"))
    async def cmd_stop(message: Message) -> None:
        if not app.allowed(message.from_user.id if message.from_user else None):
            return
        if not app.running:
            await send_html(message.chat.id, ui.error_card("IDLE", "no batch is running"))
            return
        app.cancel.set()
        app.pool.cancel.set()
        await send_html(message.chat.id, ui.stopped_card(), stop_keyboard())

    @dp.message(Command("run"))
    async def cmd_run(message: Message) -> None:
        if not app.allowed(message.from_user.id if message.from_user else None):
            return
        parts = (message.text or "").split()
        raw = parts[1] if len(parts) > 1 else "1"
        if not raw.isdigit():
            await send_html(message.chat.id, ui.error_card("BAD COUNT", "usage: /run 3"))
            return
        count = max(1, min(int(raw), config.max_per_run, 10))
        await run_batch(app, message.chat.id, count)

    @dp.callback_query(F.data.startswith("run:"))
    async def cb_run(callback: CallbackQuery) -> None:
        await callback.answer()
        if not app.allowed(callback.from_user.id) or callback.message is None:
            return
        try:
            raw = callback.data.split(":", 1)[1]
        except (ValueError, IndexError):
            return
        if not raw.isdigit():
            return
        count = max(1, min(int(raw), config.max_per_run, 10))
        await run_batch(app, callback.message.chat.id, count)

    @dp.callback_query(F.data == "stop")
    async def cb_stop(callback: CallbackQuery) -> None:
        await callback.answer()
        if not app.allowed(callback.from_user.id) or callback.message is None:
            return
        if not app.running:
            await send_html(callback.message.chat.id, ui.error_card("IDLE", "no batch is running"))
            return
        app.cancel.set()
        app.pool.cancel.set()
        await send_html(callback.message.chat.id, ui.stopped_card())

    @dp.callback_query(F.data.startswith("menu:"))
    async def cb_menu(callback: CallbackQuery) -> None:
        await callback.answer()
        if not app.allowed(callback.from_user.id) or callback.message is None:
            return
        action = callback.data.split(":", 1)[1]
        handlers = {
            "start": show_start,
            "status": show_status,
            "accounts": show_accounts,
            "link": show_link,
            "help": show_help,
        }
        handler = handlers.get(action)
        if handler:
            await handler(callback.message.chat.id)

    @dp.message()
    async def fallback(message: Message) -> None:
        if not app.allowed(message.from_user.id if message.from_user else None):
            return
        text = (message.text or "").strip()
        # A pasted invite link should set the active referral link even when
        # the user omits the /setlink prefix. cmd_setlink assumes that prefix
        # is present in its split, so we duplicate the storage logic here.
        if text.startswith("http") and "heyeddie.ai" in text:
            app.link = text.rstrip("., ")
            app.store.set_setting("referral_link", app.link)
            await send_html(message.chat.id, ui.link_card(app.link), main_keyboard())
            return
        await send_html(message.chat.id, ui.error_card("UNKNOWN", "send /help for the command list"))

    return dp


async def main() -> None:
    global bot
    if not config.bot_token:
        log.error("BOT_TOKEN is empty. copy .env.example to .env and set your token.")
        sys.exit(1)
    if not config.sample_wav.exists():
        log.error("sample audio missing. run: python make_sample.py")
        sys.exit(1)

    bot = Bot(token=config.bot_token)
    store = Store(config.db_path)
    app = App(bot, store)
    dp = build_dispatcher(app)
    asyncio.create_task(app.pool.warm_forever(config.parallel_workers))

    me = await bot.get_me()
    log.info("logged in as @%s · %d parallel workers", me.username, config.parallel_workers)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
