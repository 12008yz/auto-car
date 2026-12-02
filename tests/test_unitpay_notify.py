from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock


def _reset_billing_module() -> None:
    import billing.service as svc

    svc._initialized = False


class TestUnitpayNotify(unittest.TestCase):
    def test_payment_ok_text_ru_credits(self) -> None:
        import config
        from billing.db import init_db
        from billing.service import ensure_user
        from billing.skus import get_sku
        from billing.webhook import _payment_ok_text

        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        old_db = config.BILLING_DB_PATH
        try:
            config.BILLING_DB_PATH = Path(tmp.name) / "b.sqlite3"
            _reset_billing_module()
            init_db()
            ensure_user(42, "ru")
            text = _payment_ok_text(
                telegram_id=42,
                sku=get_sku("credits_20"),
                language_code="ru",
            )
            self.assertIn("Оплата прошла", text)
            self.assertIn("20 кредитов", text)
            self.assertIn("/balance", text)
        finally:
            config.BILLING_DB_PATH = old_db
            _reset_billing_module()
            tmp.cleanup()

    def test_resolve_sku_from_order_id(self) -> None:
        from billing.skus import get_sku
        from billing.webhook import _resolve_sku

        sku = _resolve_sku(
            {"order": {"sku": "credits_50", "telegram_id": 1}, "sku": None}
        )
        self.assertEqual(sku, get_sku("credits_50"))

    def test_notify_skips_duplicate_and_sends_once(self) -> None:
        import config
        from billing.db import init_db
        from billing.service import ensure_user
        from billing.skus import get_sku
        from billing.webhook import _notify_unitpay_paid

        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        old_db = config.BILLING_DB_PATH
        bot = SimpleNamespace(send_message=AsyncMock())
        request = SimpleNamespace(app={"bot": bot})

        async def _run() -> None:
            await _notify_unitpay_paid(
                request,  # type: ignore[arg-type]
                {"ok": True, "duplicate": True, "order": {"telegram_id": 7}},
            )
            bot.send_message.assert_not_called()

            ensure_user(7, "ru")
            await _notify_unitpay_paid(
                request,  # type: ignore[arg-type]
                {
                    "ok": True,
                    "duplicate": False,
                    "order": {"telegram_id": 7},
                    "sku": get_sku("credits_50"),
                },
            )
            bot.send_message.assert_awaited_once()
            args, kwargs = bot.send_message.await_args
            self.assertEqual(args[0], 7)
            self.assertIn("Оплата прошла", args[1])
            self.assertEqual(kwargs.get("parse_mode"), "HTML")

        try:
            config.BILLING_DB_PATH = Path(tmp.name) / "b.sqlite3"
            _reset_billing_module()
            init_db()
            asyncio.run(_run())
        finally:
            config.BILLING_DB_PATH = old_db
            _reset_billing_module()
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
