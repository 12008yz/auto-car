from __future__ import annotations

import asyncio
import logging
import sys

from aiogram import Bot, Dispatcher

from billing.db import init_db
from billing.handlers import router as billing_router
from billing.webhook import start_billing_server
from bot import ui
from bot.handlers import router
from config import (
    BILLING_HTTP_HOST,
    BILLING_HTTP_PORT,
    BILLING_PUBLIC_BASE_URL,
    LLM_API_KEY,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_PROXY,
    UNITPAY_PUBLIC_KEY,
    UNITPAY_SECRET_KEY,
)
from rag.pipeline import get_embedder

_PLACEHOLDERS = {"", "123456:replace_me", "sk-replace_me", "replace_me"}


def _is_missing(value: str) -> bool:
    v = (value or "").strip()
    return v in _PLACEHOLDERS or v.endswith("replace_me")


def require_secrets() -> None:
    missing: list[str] = []
    if _is_missing(TELEGRAM_BOT_TOKEN):
        missing.append("TELEGRAM_BOT_TOKEN")
    if _is_missing(LLM_API_KEY):
        missing.append("LLM_API_KEY")
    if not missing:
        return
    names = ", ".join(missing)
    raise SystemExit(
        f"Не заданы ключи: {names}.\n"
        "Откройте файл .env в папке проекта и вставьте:\n"
        "  TELEGRAM_BOT_TOKEN — токен от @BotFather\n"
        "  LLM_API_KEY — ключ AITunnel (sk-aitunnel-... из кабинета)\n"
        "Затем снова запустите run_bot.cmd"
    )


async def _run() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stdout,
    )
    log = logging.getLogger(__name__)
    init_db()
    log.info("Billing DB ready.")
    try:
        runner = await start_billing_server(BILLING_HTTP_HOST, BILLING_HTTP_PORT)
        public = BILLING_PUBLIC_BASE_URL or f"http://{BILLING_HTTP_HOST}:{BILLING_HTTP_PORT}"
        log.info(
            "UnitPay handler: %s/billing/unitpay (listen %s:%s)",
            public.rstrip("/"),
            BILLING_HTTP_HOST,
            BILLING_HTTP_PORT,
        )
        from billing.pay import _public_base_ready

        if not _public_base_ready():
            log.warning(
                "BILLING_PUBLIC_BASE_URL не готов (нужен реальный https://домен) — "
                "см. docs/deploy-regru.md."
            )
        if not UNITPAY_PUBLIC_KEY or not UNITPAY_SECRET_KEY:
            log.warning(
                "UNITPAY_PUBLIC_KEY / UNITPAY_SECRET_KEY не заданы — "
                "оплата ₽ недоступна до ключей из кабинета UnitPay."
            )
        from billing.legal_site import merchant_ready

        if not merchant_ready():
            log.warning(
                "Реквизиты/домен для UnitPay неполные "
                "(MERCHANT_* , BOT_USERNAME, BILLING_PUBLIC_BASE_URL) — "
                "заполните до подачи на модерацию."
            )
    except OSError as exc:
        log.warning("Billing HTTP server not started: %s", exc)
        runner = None

    log.info("Загружаю модель поиска по документам…")
    get_embedder()
    session = None
    if TELEGRAM_PROXY:
        from aiogram.client.session.aiohttp import AiohttpSession

        session = AiohttpSession(proxy=TELEGRAM_PROXY)
        log.info("Telegram через прокси: %s", TELEGRAM_PROXY.split("@")[-1])
    bot = Bot(token=TELEGRAM_BOT_TOKEN, session=session) if session else Bot(
        token=TELEGRAM_BOT_TOKEN
    )
    if runner is not None:
        # Same Application instance serves /billing/unitpay; pay handler DMs via this bot.
        runner.app["bot"] = bot
        log.info("UnitPay notify: bot attached to billing HTTP app.")
    try:
        await bot.set_my_commands(ui.BOT_COMMANDS)
    except Exception as exc:
        # На части VPS первый запрос к api.telegram.org таймаутит — polling всё равно стартуем.
        log.warning("set_my_commands не удался (%s) — продолжаю запуск.", exc)
    dp = Dispatcher()
    dp.include_router(billing_router)
    dp.include_router(router)
    log.info("Бот запущен, ожидает сообщения в Telegram.")
    try:
        await dp.start_polling(bot)
    finally:
        if runner is not None:
            await runner.cleanup()
        await bot.session.close()


def main() -> None:
    require_secrets()
    asyncio.run(_run())
