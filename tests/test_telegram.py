import json
import unittest
from unittest.mock import patch

from bot.telegram import Telegram


class TelegramPayloadTests(unittest.TestCase):
    def test_send_message_includes_inline_keyboard(self):
        tg = Telegram("token", "42")
        keyboard = {"inline_keyboard": [[{"text": "✍️", "callback_data": "letter:1"}]]}
        with patch.object(tg, "_call", return_value={"ok": True}) as call:
            ok = tg.send_message("Привет", reply_markup=keyboard)
        self.assertTrue(ok)
        method, payload = call.call_args.args
        self.assertEqual(method, "sendMessage")
        self.assertEqual(payload["chat_id"], "42")
        self.assertEqual(json.loads(payload["reply_markup"]), keyboard)
        self.assertEqual(payload["parse_mode"], "HTML")

    def test_get_updates_allows_callback_queries(self):
        tg = Telegram("token", "42")
        with patch.object(tg, "_call", return_value={"ok": True, "result": []}) as call:
            tg.get_updates(offset=10, timeout=1)
        method, payload = call.call_args.args
        self.assertEqual(method, "getUpdates")
        self.assertEqual(payload["offset"], 10)
        self.assertEqual(
            json.loads(payload["allowed_updates"]),
            ["message", "callback_query"],
        )

    def test_answer_callback_query(self):
        tg = Telegram("token", "42")
        with patch.object(tg, "_call", return_value={"ok": True}) as call:
            ok = tg.answer_callback_query("cb1", "Генерирую…", show_alert=True)
        self.assertTrue(ok)
        method, payload = call.call_args.args
        self.assertEqual(method, "answerCallbackQuery")
        self.assertEqual(payload["callback_query_id"], "cb1")
        self.assertEqual(payload["text"], "Генерирую…")
        self.assertEqual(payload["show_alert"], "true")


if __name__ == "__main__":
    unittest.main()
