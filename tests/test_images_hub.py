from __future__ import annotations

import tempfile
import unittest
from pathlib import Path


class TestImagesHub(unittest.TestCase):
    def test_ui_images_button_and_hub(self) -> None:
        from bot import ui

        self.assertEqual(ui.BTN_IMAGES, "Изображения")
        self.assertIn(ui.BTN_IMAGES, ui.REPLY_BUTTONS)
        labels = [
            btn.text
            for row in ui.main_reply_keyboard().keyboard
            for btn in row
        ]
        self.assertIn("Изображения", labels)
        self.assertNotIn("Карточка", labels)

        hub = ui.images_hub_inline()
        data = [b.callback_data for row in hub.inline_keyboard for b in row]
        self.assertIn("menu:card", data)
        self.assertIn("menu:img_generate", data)
        self.assertIn("menu:img_edit", data)

        welcome = ui.welcome_text("Денис")
        self.assertIn("Чем займёмся", welcome)
        self.assertIn("поболтать", welcome)
        home = {
            b.callback_data
            for row in ui.home_inline().inline_keyboard
            for b in row
            if b.callback_data
        }
        self.assertIn("menu:images", home)
        self.assertIn("menu:docs", home)

    def test_session_image_mode(self) -> None:
        from bot.session import UserSession

        s = UserSession(user_id=1)
        s.set_image_mode("generate")
        self.assertEqual(s.image_mode, "generate")
        self.assertFalse(s.card_mode)
        s.set_image_mode("card")
        self.assertTrue(s.card_mode)
        s.clear_image_mode()
        self.assertEqual(s.image_mode, "")
        self.assertFalse(s.card_mode)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = b"\x89PNG\r\n\x1a\n" + b"x" * 20
            path = s.save_last_image(root, data)
            self.assertTrue(path.exists())
            self.assertTrue(s.has_last_image(root))
            self.assertEqual(s.read_last_image(root), data)

    def test_image_billing_sku(self) -> None:
        from billing.skus import ACTION_COST, FREE_DAILY

        self.assertEqual(ACTION_COST["image"], 2)
        self.assertEqual(FREE_DAILY["image"], 1)
        self.assertEqual(FREE_DAILY["ask"], 5)

    def test_image_heuristics(self) -> None:
        from llm.client import (
            looks_like_bot_meta,
            looks_like_chitchat,
            looks_like_image_edit,
            looks_like_image_generate,
            looks_like_new_image_request,
        )

        self.assertTrue(looks_like_image_generate("Нарисуй кота в космосе"))
        self.assertTrue(looks_like_image_edit("убери фон"))
        self.assertTrue(looks_like_new_image_request("заново"))
        self.assertFalse(looks_like_image_generate("привет"))
        # «ок» не должен ловить «сколько»
        self.assertTrue(looks_like_chitchat("ок"))
        self.assertTrue(looks_like_chitchat("Привет браток"))
        self.assertTrue(looks_like_chitchat("Ало"))
        self.assertTrue(looks_like_bot_meta("Что можешь делать?"))
        self.assertFalse(looks_like_chitchat("сколько стоит"))
        self.assertFalse(looks_like_chitchat("Замени Иванова на Петрова"))

    def test_internal_workspace_files_skipped(self) -> None:
        from pathlib import Path

        from config import is_internal_workspace_file
        from rag.pipeline import DocumentIndex, IndexedFile

        self.assertTrue(is_internal_workspace_file("card_style_count.txt"))
        self.assertFalse(is_internal_workspace_file("договор.docx"))
        idx = DocumentIndex()
        idx.files.append(
            IndexedFile(
                path=Path("card_style_count.txt"),
                name="card_style_count.txt",
                chunks=[],
            )
        )
        self.assertEqual(idx.drop_files_by_names({"card_style_count.txt"}), 1)
        self.assertEqual(len(idx.files), 0)

    def test_consume_image_separate_from_card(self) -> None:
        import config
        from billing.db import init_db
        from billing.service import consume, get_balance, ensure_user
        import billing.service as svc

        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        old_db = config.BILLING_DB_PATH
        old_open = config.BILLING_OPEN_ACCESS
        try:
            config.BILLING_DB_PATH = Path(tmp.name) / "b.sqlite3"
            config.BILLING_OPEN_ACCESS = False
            svc._initialized = False
            init_db()
            uid = 88001
            ensure_user(uid, "ru")
            self.assertTrue(consume(uid, "card", "ru").ok)
            self.assertTrue(consume(uid, "image", "ru").ok)
            bal = get_balance(uid, "ru")
            self.assertEqual(bal.daily_card, 1)
            self.assertEqual(bal.daily_image, 1)
            # второе image — кредиты (баланс 0) → отказ
            blocked = consume(uid, "image", "ru")
            self.assertFalse(blocked.ok)
        finally:
            config.BILLING_DB_PATH = old_db
            config.BILLING_OPEN_ACCESS = old_open
            svc._initialized = False
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
