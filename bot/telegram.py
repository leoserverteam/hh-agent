"""Минимальный клиент Telegram Bot API (sendMessage, getUpdates, callback)."""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("hh-agent.telegram")


class Telegram:
    def __init__(self, token: str, chat_id: str, timeout: int = 35) -> None:
        self.token = token
        self.chat_id = str(chat_id)
        self.timeout = timeout
        self.api_base = f"https://api.telegram.org/bot{token}"

    def _call(self, method: str, payload: dict, timeout: int | None = None) -> dict:
        data = urllib.parse.urlencode(payload).encode("utf-8")
        request = urllib.request.Request(
            f"{self.api_base}/{method}",
            data=data,
            headers={"User-Agent": "hh-agent/1.0"},
        )
        with urllib.request.urlopen(request, timeout=timeout or self.timeout) as response:
            return json.loads(response.read().decode("utf-8", "replace"))

    def send_message(
        self,
        text: str,
        disable_notification: bool = False,
        reply_markup: dict | str | None = None,
    ) -> bool:
        payload = {
            "chat_id": self.chat_id,
            "text": text[:4096],
            "parse_mode": "HTML",
            "disable_web_page_preview": "true",
        }
        if disable_notification:
            payload["disable_notification"] = "true"
        if reply_markup is not None:
            payload["reply_markup"] = (
                reply_markup
                if isinstance(reply_markup, str)
                else json.dumps(reply_markup, ensure_ascii=False)
            )
        try:
            response = self._call("sendMessage", payload)
            return bool(response.get("ok"))
        except urllib.error.HTTPError as error:
            body = error.read().decode("utf-8", "replace")
            log.error("sendMessage HTTP %s: %s", error.code, body[:300])
        except Exception as error:  # сеть/таймаут
            log.error("sendMessage failed: %s", error)
        return False

    def answer_callback_query(
        self, callback_query_id: str, text: str = "", show_alert: bool = False
    ) -> bool:
        payload: dict = {"callback_query_id": str(callback_query_id)}
        if text:
            payload["text"] = text[:200]
        if show_alert:
            payload["show_alert"] = "true"
        try:
            response = self._call("answerCallbackQuery", payload)
            return bool(response.get("ok"))
        except urllib.error.HTTPError as error:
            body = error.read().decode("utf-8", "replace")
            log.warning("answerCallbackQuery HTTP %s: %s", error.code, body[:200])
        except Exception as error:
            log.warning("answerCallbackQuery failed: %s", error)
        return False

    def get_updates(self, offset: int | None = None, timeout: int = 15) -> list[dict]:
        payload: dict = {
            "timeout": timeout,
            "allowed_updates": '["message","callback_query"]',
        }
        if offset is not None:
            payload["offset"] = offset
        try:
            response = self._call("getUpdates", payload, timeout=timeout + 10)
        except urllib.error.HTTPError as error:
            body = error.read().decode("utf-8", "replace")
            if error.code == 409:
                log.warning(
                    "getUpdates 409 (бота опрашивает другой процесс), команды временно недоступны: %s",
                    body[:200],
                )
                time.sleep(5)
            else:
                log.warning("getUpdates HTTP %s: %s", error.code, body[:200])
                time.sleep(3)
            return []
        except Exception as error:
            log.warning("getUpdates failed: %s", error)
            time.sleep(3)
            return []
        if not response.get("ok"):
            return []
        return response.get("result", [])
