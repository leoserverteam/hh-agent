"""Логика бота: поиск вакансий по RSS hh.ru, фильтр, отправка в Telegram."""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone

from .cards import format_vacancy
from .config import load_config
from .filters import denied_keywords, geo_ok, is_fresh, score, title_ok
from .hh import HHClient, Vacancy
from .storage import Store
from .telegram import Telegram

log = logging.getLogger("hh-agent")

HELLO = (
    "🤖 hh-agent запущен.\n"
    "Слежу за новыми вакансиями hh.ru в Екатеринбурге под резюме DevOps / Infrastructure Engineer "
    "(Linux, Docker, CI/CD, Kubernetes).\n"
    "Проверка раз в {interval}. Команды: /check — проверить сейчас, /status — статистика, /help — справка."
)

HELP = (
    "Что я делаю: каждый час ищу новые вакансии на hh.ru по Екатеринбургу, "
    "фильтрую по стеку из резюме (DevOps, Linux, Docker, CI/CD, Kubernetes, инфраструктура) "
    "и присылаю карточки. Уже виденные вакансии не дублирую.\n\n"
    "Команды:\n"
    "/check — проверить новые вакансии прямо сейчас\n"
    "/status — сколько найдено и когда была последняя проверка\n"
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
        if tg.send_message(format_vacancy(vacancy, matched)):
            store.mark(vacancy, total, notified=True)
            sent += 1
            log.info("sent %s %r (score %d)", vacancy.id, vacancy.title, total)
        else:
            log.warning("не удалось отправить %s, попробую в следующий проход", vacancy.id)
            break

    store.set_meta("last_check", now.isoformat(timespec="seconds"))
    store.set_meta("initialized", "1")
    return sent


def _command_of(text: str) -> str:
    if not text.startswith("/"):
        return ""
    return text.split()[0].split("@")[0].lower()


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

    if store.get_meta("hello_sent") != "1":
        if tg.send_message(HELLO.format(interval=format_interval(interval))):
            store.set_meta("hello_sent", "1")

    log.info("started: interval=%ss area=%s db=%s", interval, cfg.get("area"), db_path)
    offset: int | None = None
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
                message = update.get("message") or {}
                if str((message.get("chat") or {}).get("id", "")) != chat_id:
                    continue
                command = _command_of((message.get("text") or "").strip())
                if command in {"/start", "/help"}:
                    tg.send_message(HELP)
                elif command == "/check":
                    sent = run_check(cfg, store, client, tg)
                    next_run = time.monotonic() + interval
                    if sent:
                        tg.send_message(f"Проверка завершена: отправил {sent} нов. вакансий.")
                    else:
                        tg.send_message("Проверка завершена: новых подходящих вакансий нет.")
                elif command == "/status":
                    stats = store.stats()
                    tg.send_message(
                        "📊 Статистика\n"
                        f"Всего просмотрено: {stats['total']}\n"
                        f"Отправлено: {stats['notified']}\n"
                        f"Последняя проверка (UTC): {stats['last_check']}"
                    )
    except KeyboardInterrupt:
        log.info("stopped by user")
    finally:
        store.close()
    return 0
