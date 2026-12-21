"""Логика бота: поиск вакансий по RSS hh.ru, фильтр, отправка в Telegram."""

from __future__ import annotations

import html
import logging
import os
import time
from datetime import datetime, timezone

from .cards import format_letter, format_vacancy, letter_keyboard
from .config import load_config
from .filters import denied_keywords, geo_ok, is_fresh, score, title_ok
from .hh import HHClient, Vacancy
from .llm import LetterGenerator, LLMError, LLMLimitError
from .storage import Store
from .telegram import Telegram

log = logging.getLogger("hh-agent")

HELLO = (
    "🤖 hh-agent запущен.\n"
    "Слежу за новыми вакансиями hh.ru в Екатеринбурге под резюме DevOps / Infrastructure Engineer "
    "(Linux, Docker, CI/CD, Kubernetes).\n"
    "Проверка раз в {interval}. Под подходящей вакансией — кнопка «✍️ Написать письмо».\n"
    "Команды: /check — проверить сейчас, /status — статистика, /help — справка."
)

HELP = (
    "Что я делаю: каждый час ищу новые вакансии на hh.ru по Екатеринбургу, "
    "фильтрую по стеку из резюме (DevOps, Linux, Docker, CI/CD, Kubernetes, инфраструктура) "
    "и присылаю карточки. Уже виденные вакансии не дублирую.\n\n"
    "✍️ Кнопка «Написать письмо» под карточкой генерирует сопроводительное письмо "
    "через OpenCode (бесплатная DeepSeek) по фактам из резюме. Готовое письмо "
    "сохраняется в базе — повторное нажатие не тратит лимит.\n\n"
    "Команды:\n"
    "/check — проверить новые вакансии прямо сейчас\n"
    "/status — сколько найдено, отправлено и когда была последняя проверка\n"
    "/help — эта справка"
)


def format_interval(seconds: int) -> str:
    if seconds % 3600 == 0:
        hours = seconds // 3600
        return f"{hours} ч"
    if seconds % 60 == 0:
        return f"{seconds // 60} мин"
    return f"{seconds} сек"


def collect_candidates(
    cfg: dict, store: Store, client: HHClient
) -> list[tuple[Vacancy, int, list[dict]]]:
    """Собирает новые вакансии, прошедшие фильтр по названию, гео и скорингу."""
    found: dict[str, Vacancy] = {}
    for query in cfg.get("queries", []):
        try:
            items = client.fetch_rss(query, cfg.get("area", "3"))
        except Exception as error:
            log.warning("RSS %r failed: %s", query, error)
            continue
        fresh_by_title = 0
        for vacancy in items:
            if vacancy.id in found or store.seen(vacancy.id):
                continue
            if not title_ok(vacancy, cfg):
                continue
            found[vacancy.id] = vacancy
            fresh_by_title += 1
        log.info("query %r: %d items, %d new by title", query, len(items), fresh_by_title)

    ordered = sorted(
        found.values(), key=lambda v: (v.pub_date or "", v.id), reverse=True
    )
    limit = int(cfg.get("max_detail_fetches_per_run", 25))
    if len(ordered) > limit:
        log.info("ограничиваю проверку деталей: %d из %d новых", limit, len(ordered))
        ordered = ordered[:limit]

    accepted: list[tuple[Vacancy, int, list[dict]]] = []
    min_score = int(cfg.get("min_score", 5))
    for vacancy in ordered:
        client.fetch_details(vacancy)
        if not geo_ok(vacancy, cfg) or denied_keywords(vacancy, cfg):
            log.info("skip %s %r: другой город/стоп-слово (%s)", vacancy.id, vacancy.title, vacancy.address)
            store.mark(vacancy, 0, notified=False)
            continue
        total, matched = score(vacancy, cfg)
        if total < min_score:
            log.info("skip %s %r: score %d < %d (%s)", vacancy.id, vacancy.title, total, min_score, vacancy.address)
            store.mark(vacancy, total, notified=False)
            continue
        accepted.append((vacancy, total, matched))
    return accepted


def run_check(cfg: dict, store: Store, client: HHClient, tg: Telegram) -> int:
    """Один проход: собрать, отфильтровать, отправить. Возвращает число отправленных."""
    now = datetime.now(timezone.utc)
    initialized = store.get_meta("initialized") == "1"
    accepted = collect_candidates(cfg, store, client)

    max_per_run = int(cfg.get("max_per_run", 10))
    fresh_days = int(cfg.get("first_run_fresh_days", 2))
    sent = 0

    for vacancy, total, matched in accepted:
        if not initialized and not is_fresh(vacancy, fresh_days, now):
            store.mark(vacancy, total, notified=False)
            continue
        if sent >= max_per_run:
            log.info("лимит %d отправок за проход достигнут, остальное — в следующий раз", max_per_run)
            break
        if tg.send_message(
            format_vacancy(vacancy, matched),
            reply_markup=letter_keyboard(vacancy.id),
        ):
            store.mark(vacancy, total, notified=True)
            sent += 1
            log.info("sent %s %r (score %d)", vacancy.id, vacancy.title, total)
        else:
            log.warning("не удалось отправить %s, попробую в следующий проход", vacancy.id)
            break

    store.set_meta("last_check", now.isoformat(timespec="seconds"))
    store.set_meta("initialized", "1")
    return sent


def handle_letter_request(
    store: Store,
    client: HHClient,
    tg: Telegram,
    generator: LetterGenerator,
    vacancy_id: str,
    callback_id: str,
) -> bool:
    """Обрабатывает нажатие inline-кнопки «Написать письмо»."""
    vacancy = store.get(vacancy_id)
    if vacancy is None:
        tg.answer_callback_query(callback_id, "Вакансия не найдена в базе", show_alert=True)
        return False

    cached = store.get_letter(vacancy_id)
    if cached:
        tg.answer_callback_query(callback_id, "Письмо уже готово, отправляю…")
        tg.send_message(format_letter(vacancy, cached))
        return True

    if not vacancy.description:
        client.fetch_details(vacancy)
        store.update_details(vacancy)
    if not vacancy.description:
        tg.answer_callback_query(
            callback_id, "Не удалось загрузить описание вакансии", show_alert=True
        )
        return False

    tg.answer_callback_query(callback_id, "Генерирую письмо, это займёт ~10–20 секунд…")
    try:
        letter = generator.generate(vacancy)
    except LLMLimitError as error:
        log.warning("letter %s: limit reached: %s", vacancy_id, error)
        tg.send_message(
            "⚠️ Бесплатный лимит OpenCode исчерпан. "
            "Попробуй кнопку позже — доступ обычно возвращается в течение часа."
        )
        return False
    except LLMError as error:
        log.warning("letter %s failed: %s", vacancy_id, error)
        tg.send_message(
            "⚠️ Не удалось сгенерировать письмо: "
            f"{html.escape(str(error)[:300], quote=False)}"
        )
        return False
    except Exception as error:  # не роняем цикл бота из-за неожиданного сбоя
        log.exception("letter %s unexpected error: %s", vacancy_id, error)
        tg.send_message("⚠️ Внутренняя ошибка при генерации письма. Попробуй позже.")
        return False

    store.set_letter(vacancy_id, letter)
    tg.send_message(format_letter(vacancy, letter))
    log.info("letter sent for %s %r (%d chars)", vacancy.id, vacancy.title, len(letter))
    return True


def _command_of(text: str) -> str:
    if not text.startswith("/"):
        return ""
    return text.split()[0].split("@")[0].lower()


def handle_update(
    cfg: dict,
    store: Store,
    client: HHClient,
    tg: Telegram,
    generator: LetterGenerator,
    update: dict,
    chat_id: str,
) -> bool:
    """Обрабатывает один update Telegram. Возвращает True, если запускалась проверка."""
    callback = update.get("callback_query")
    if callback:
        message = callback.get("message") or {}
        if str((message.get("chat") or {}).get("id", "")) != chat_id:
            return False
        callback_id = str(callback.get("id") or "")
        data = str(callback.get("data") or "")
        if data.startswith("letter:") and callback_id:
            vacancy_id = data.split(":", 1)[1].strip()
            if vacancy_id:
                handle_letter_request(store, client, tg, generator, vacancy_id, callback_id)
            else:
                tg.answer_callback_query(callback_id, "Некорректная кнопка", show_alert=True)
        elif callback_id:
            tg.answer_callback_query(callback_id)
        return False

    message = update.get("message") or {}
    if str((message.get("chat") or {}).get("id", "")) != chat_id:
        return False
    command = _command_of((message.get("text") or "").strip())
    if command in {"/start", "/help"}:
        tg.send_message(HELP)
    elif command == "/check":
        sent = run_check(cfg, store, client, tg)
        if sent:
            tg.send_message(f"Проверка завершена: отправил {sent} нов. вакансий.")
        else:
            tg.send_message("Проверка завершена: новых подходящих вакансий нет.")
        return True
    elif command == "/status":
        stats = store.stats()
        tg.send_message(
            "📊 Статистика\n"
            f"Всего просмотрено: {stats['total']}\n"
            f"Отправлено: {stats['notified']}\n"
            f"Сопроводительных писем: {stats['letters']}\n"
            f"Последняя проверка (UTC): {stats['last_check']}"
        )
    return False


def main() -> int:
    cfg = load_config()
    token = os.environ.get("BOT_API", "").strip()
    chat_id = os.environ.get("CHAT_ID", "").strip()
    if not token or not chat_id:
        log.error("нужны переменные окружения BOT_API и CHAT_ID")
        return 2

    db_path = os.environ.get("DB_PATH", "/data/hh.db")
    interval = max(300, int(cfg.get("check_interval_sec", 3600)))
    store = Store(db_path)
    tg = Telegram(token, chat_id)
    client = HHClient(delay=float(os.environ.get("HH_DELAY_SEC", "1.0")))
    generator = LetterGenerator(cfg)

    if store.get_meta("hello_sent") != "1":
        if tg.send_message(HELLO.format(interval=format_interval(interval))):
            store.set_meta("hello_sent", "1")

    saved_offset = store.get_meta("telegram_offset")
    offset: int | None = (
        int(saved_offset) if saved_offset and saved_offset.isdigit() else None
    )
    log.info(
        "started: interval=%ss area=%s db=%s llm=%s",
        interval,
        cfg.get("area"),
        db_path,
        generator.model,
    )
    next_run = time.monotonic() + 3

    try:
        while True:
            if time.monotonic() >= next_run:
                sent = run_check(cfg, store, client, tg)
                log.info("check finished: sent=%d", sent)
                next_run = time.monotonic() + interval

            remaining = next_run - time.monotonic()
            poll_timeout = int(min(20, max(1, remaining - 2)))
            for update in tg.get_updates(offset, timeout=poll_timeout):
                offset = int(update["update_id"]) + 1
                ran_check = handle_update(
                    cfg, store, client, tg, generator, update, chat_id
                )
                store.set_meta("telegram_offset", str(offset))
                if ran_check:
                    next_run = time.monotonic() + interval
    except KeyboardInterrupt:
        log.info("stopped by user")
    finally:
        store.close()
    return 0
