"""Логика бота: поиск вакансий по RSS hh.ru, фильтр, карточки, подборка, письма."""

from __future__ import annotations

import html
import logging
import os
import time
from datetime import datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo

from .cards import (
    BUTTON_CHECK,
    BUTTON_DIGEST,
    BUTTON_STATUS,
    digest_keyboard,
    format_digest,
    format_letter,
    format_vacancy,
    letter_keyboard,
    main_keyboard,
)
from .config import load_config
from .filters import denied_keywords, is_fresh, location_ok, score, title_ok
from .hh import HHClient, Vacancy
from .llm import LetterGenerator, LLMError, LLMLimitError
from .storage import Store
from .telegram import Telegram

log = logging.getLogger("hh-agent")

HELLO = (
    "🤖 hh-agent запущен.\n"
    "Слежу за новыми вакансиями hh.ru под резюме DevOps / Infrastructure Engineer "
    "(Екатеринбург + удалёнка по России).\n"
    "Проверка раз в {interval}. Раз в день в {digest_time} присылаю подборку из {digest_size} вакансий.\n"
    "Кнопки внизу: «📋 Подборка вакансий», «🔎 Проверить сейчас», «📊 Статус»."
)

UPGRADE = (
    "📋 Добавил подборку вакансий: раз в день в {digest_time} (Екатеринбург) будет приходить "
    "топ-{digest_size} по резюме — Екатеринбург и удалёнка по России, включая Москву.\n"
    "Кнопка «Подборка вакансий» внизу — получить её прямо сейчас. "
    "Под подборкой будут кнопки «✍️ Письмо N» для генерации сопроводительного."
)

HELP = (
    "Что я делаю: каждый час ищу новые вакансии на hh.ru по Екатеринбургу и удалёнке "
    "(Москва и другие города, если формат «удалённо»), фильтрую по стеку из резюме "
    "(Linux, Docker, CI/CD, Kubernetes, инфраструктура) и присылаю карточки. "
    "Уже виденные вакансии не дублирую.\n\n"
    "📋 Подборка: раз в день в {digest_time} приходит топ-{digest_size} активных вакансий, "
    "а кнопкой «Подборка вакансий» можно получить её в любой момент. "
    "Под подборкой — кнопки «✍️ Письмо N».\n\n"
    "✍️ Кнопка «Написать письмо» под карточкой генерирует сопроводительное письмо "
    "через OpenCode (бесплатная DeepSeek) по фактам из резюме. Готовое письмо "
    "сохраняется в базе — повторное нажатие не тратит лимит.\n\n"
    "Команды: /check (проверить сейчас), /digest (подборка), /status (статистика), /help."
)


def format_interval(seconds: int) -> str:
    if seconds % 3600 == 0:
        hours = seconds // 3600
        return f"{hours} ч"
    if seconds % 60 == 0:
        return f"{seconds // 60} мин"
    return f"{seconds} сек"


def digest_timezone(cfg: dict) -> tzinfo:
    digest_cfg = cfg.get("digest") or {}
    name = str(digest_cfg.get("timezone") or "Asia/Yekaterinburg")
    try:
        return ZoneInfo(name)
    except Exception:
        # Екатеринбург — фиксированный UTC+5 без перехода на летнее время.
        return timezone(timedelta(hours=5))


def next_digest_at(now_local: datetime, hour: int = 12, minute: int = 0) -> datetime:
    """Ближайшие локальные hour:minute строго в будущем."""
    target = now_local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now_local:
        target += timedelta(days=1)
    return target


def search_scopes(cfg: dict) -> list[tuple[str, bool]]:
    """Пары (area, только удалёнка): Екатеринбург + удалёнка по России."""
    scopes: list[tuple[str, bool]] = [(str(cfg.get("area", "3")), False)]
    remote_cfg = cfg.get("remote_search") or {}
    if remote_cfg.get("enabled", False):
        remote_area = str(remote_cfg.get("area", "113"))
        scope = (remote_area, True)
        if scope not in scopes:
            scopes.append(scope)
    return scopes


def collect_rss(cfg: dict, client: HHClient) -> dict[str, Vacancy]:
    """Все актуальные вакансии из RSS по всем областям поиска, после фильтра названий."""
    remote_cfg = cfg.get("remote_search") or {}
    schedule = str(remote_cfg.get("schedule", "remote"))
    active: dict[str, Vacancy] = {}
    for area, remote in search_scopes(cfg):
        for query in cfg.get("queries", []):
            try:
                items = client.fetch_rss(
                    query, area, remote=remote, schedule=schedule
                )
            except Exception as error:
                log.warning(
                    "RSS %r area=%s remote=%s failed: %s", query, area, remote, error
                )
                continue
            passed = 0
            for vacancy in items:
                if vacancy.id in active or not title_ok(vacancy, cfg):
                    continue
                active[vacancy.id] = vacancy
                passed += 1
            log.info(
                "RSS %r area=%s remote=%s: %d items, %d passed title",
                query, area, remote, len(items), passed,
            )
    return active


def collect_candidates(
    cfg: dict, store: Store, client: HHClient
) -> list[tuple[Vacancy, int, list[dict]]]:
    """Собирает новые вакансии, прошедшие фильтр по названию, гео/удалёнке и скорингу."""
    active = collect_rss(cfg, client)
    found = {
        vacancy_id: vacancy
        for vacancy_id, vacancy in active.items()
        if not store.seen(vacancy_id)
    }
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
        if not location_ok(vacancy, cfg) or denied_keywords(vacancy, cfg):
            log.info(
                "skip %s %r: другой город/стоп-слово (%s; %s)",
                vacancy.id, vacancy.title, vacancy.address, vacancy.region,
            )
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


def _apply_cached_details(vacancy: Vacancy, cached: Vacancy) -> None:
    vacancy.description = cached.description
    vacancy.address = cached.address
    vacancy.experience = cached.experience
    vacancy.formats = cached.formats
    if not vacancy.company:
        vacancy.company = cached.company
    if not vacancy.salary:
        vacancy.salary = cached.salary
    if not vacancy.region:
        vacancy.region = cached.region


def collect_digest(cfg: dict, store: Store, client: HHClient) -> list[Vacancy]:
    """Топ активных вакансий для подборки: Екатеринбург + удалёнка по России."""
    digest_cfg = cfg.get("digest") or {}
    size = max(1, int(digest_cfg.get("size", 10)))
    min_score = int(digest_cfg.get("min_score", 3))
    max_fetches = max(0, int(digest_cfg.get("max_detail_fetches", 40)))

    active = collect_rss(cfg, client)
    pool_raw: list[tuple[Vacancy, bool]] = []
    fetch_queue: list[tuple[Vacancy, bool]] = []

    for vacancy in active.values():
        cached = store.get(vacancy.id)
        if cached and cached.description and cached.formats:
            _apply_cached_details(vacancy, cached)
            pool_raw.append((vacancy, False))
        else:
            # exists=True — уже была в базе (например, старая запись без формата работы).
            fetch_queue.append((vacancy, cached is not None))

    fetch_queue.sort(
        key=lambda pair: (pair[0].pub_date or "", pair[0].id), reverse=True
    )
    if len(fetch_queue) > max_fetches:
        log.info(
            "digest: ограничиваю загрузку деталей %d из %d",
            max_fetches, len(fetch_queue),
        )
    for vacancy, existed in fetch_queue[:max_fetches]:
        client.fetch_details(vacancy)
        if existed:
            store.update_details(vacancy)
        pool_raw.append((vacancy, not existed))

    pool: list[tuple[Vacancy, int, bool]] = []
    for vacancy, is_new in pool_raw:
        if not location_ok(vacancy, cfg) or denied_keywords(vacancy, cfg):
            if is_new:
                # Отсеянные новые вакансии запоминаем, чтобы не качать их страницы повторно.
                store.mark(vacancy, 0, notified=False)
            continue
        total, _matched = score(vacancy, cfg)
        if total < min_score:
            if is_new:
                store.mark(vacancy, total, notified=False)
            continue
        pool.append((vacancy, total, is_new))

    pool.sort(key=lambda item: (item[1], item[0].pub_date or "", item[0].id), reverse=True)
    selected = pool[:size]

    result: list[Vacancy] = []
    for vacancy, total, is_new in selected:
        if is_new:
            # Новая вакансия попала в подборку — запоминаем, чтобы не прислать её ещё и карточкой.
            store.mark(vacancy, total, notified=True)
        result.append(vacancy)
    log.info("digest: active=%d pool=%d selected=%d", len(active), len(pool), len(result))
    return result


def send_digest(cfg: dict, store: Store, client: HHClient, tg: Telegram) -> bool:
    digest_cfg = cfg.get("digest") or {}
    date_label = datetime.now(digest_timezone(cfg)).strftime("%d.%m.%Y")
    vacancies = collect_digest(cfg, store, client)
    if not vacancies:
        log.info("digest: no matching vacancies")
        return tg.send_message(
            f"📋 Подборка на {date_label}: подходящих активных вакансий не нашлось."
        )
    message = format_digest(vacancies, date_label)
    keyboard = digest_keyboard([vacancy.id for vacancy in vacancies])
    ok = tg.send_message(message, reply_markup=keyboard)
    log.info("digest sent: %d vacancies ok=%s", len(vacancies), ok)
    return ok


def handle_digest_request(
    cfg: dict,
    store: Store,
    client: HHClient,
    tg: Telegram,
    callback_id: str | None = None,
) -> bool:
    if callback_id:
        tg.answer_callback_query(callback_id, "Собираю подборку…")
    tg.send_message("⏳ Собираю подборку вакансий, проверяю hh.ru…")
    try:
        return send_digest(cfg, store, client, tg)
    except Exception as error:
        log.exception("digest failed: %s", error)
        tg.send_message(
            "⚠️ Не удалось собрать подборку: "
            f"{html.escape(str(error)[:200], quote=False)}"
        )
        return False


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
            "⚠️ Бесплатный дневной лимит OpenCode исчерпан. "
            "Попробуй кнопку позже — лимит общий для бесплатных моделей. "
            "Готовые письма из кэша открываются без лимита."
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


def _format_stats(store: Store) -> str:
    stats = store.stats()
    return (
        "📊 Статистика\n"
        f"Всего просмотрено: {stats['total']}\n"
        f"Отправлено: {stats['notified']}\n"
        f"Сопроводительных писем: {stats['letters']}\n"
        f"Последняя проверка (UTC): {stats['last_check']}"
    )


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
        elif data == "digest" and callback_id:
            handle_digest_request(cfg, store, client, tg, callback_id=callback_id)
        elif callback_id:
            tg.answer_callback_query(callback_id)
        return False

    message = update.get("message") or {}
    if str((message.get("chat") or {}).get("id", "")) != chat_id:
        return False
    raw_text = (message.get("text") or "").strip()
    command = _command_of(raw_text)

    if raw_text == BUTTON_DIGEST or command == "/digest":
        handle_digest_request(cfg, store, client, tg)
        return False

    if raw_text == BUTTON_CHECK or command == "/check":
        sent = run_check(cfg, store, client, tg)
        if sent:
            tg.send_message(f"Проверка завершена: отправил {sent} нов. вакансий.")
        else:
            tg.send_message("Проверка завершена: новых подходящих вакансий нет.")
        return True

    if raw_text == BUTTON_STATUS or command == "/status":
        tg.send_message(_format_stats(store))
        return False

    if command in {"/start", "/help"}:
        tg.send_message(HELP, reply_markup=main_keyboard())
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
    digest_cfg = cfg.get("digest") or {}
    digest_enabled = bool(digest_cfg.get("enabled", True))
    digest_hour = int(digest_cfg.get("hour", 12))
    digest_minute = int(digest_cfg.get("minute", 0))
    digest_size = int(digest_cfg.get("size", 10))
    digest_tz = digest_timezone(cfg)
    digest_time_label = f"{digest_hour:02d}:{digest_minute:02d}"
    next_digest = (
        next_digest_at(datetime.now(digest_tz), digest_hour, digest_minute)
        if digest_enabled
        else None
    )

    store = Store(db_path)
    tg = Telegram(token, chat_id)
    client = HHClient(delay=float(os.environ.get("HH_DELAY_SEC", "1.0")))
    generator = LetterGenerator(cfg)

    if store.get_meta("hello_sent") != "1":
        if tg.send_message(
            HELLO.format(
                interval=format_interval(interval),
                digest_time=digest_time_label,
                digest_size=digest_size,
            ),
            reply_markup=main_keyboard(),
        ):
            store.set_meta("hello_sent", "1")
            store.set_meta("keyboard_intro_sent", "1")
    elif store.get_meta("keyboard_intro_sent") != "1":
        if tg.send_message(
            UPGRADE.format(digest_time=digest_time_label, digest_size=digest_size),
            reply_markup=main_keyboard(),
        ):
            store.set_meta("keyboard_intro_sent", "1")

    saved_offset = store.get_meta("telegram_offset")
    offset: int | None = (
        int(saved_offset) if saved_offset and saved_offset.isdigit() else None
    )
    log.info(
        "started: interval=%ss area=%s remote=%s db=%s llm=%s next_digest=%s",
        interval,
        cfg.get("area"),
        cfg.get("remote_search", {}).get("enabled"),
        db_path,
        generator.model,
        next_digest.isoformat() if next_digest else "off",
    )
    next_run = time.monotonic() + 3

    try:
        while True:
            if digest_enabled and next_digest is not None:
                now_local = datetime.now(digest_tz)
                if now_local >= next_digest:
                    log.info("scheduled digest started (due %s)", next_digest.isoformat())
                    try:
                        send_digest(cfg, store, client, tg)
                    except Exception as error:
                        log.exception("scheduled digest failed: %s", error)
                    next_digest = next_digest_at(
                        datetime.now(digest_tz), digest_hour, digest_minute
                    )
                    log.info("next digest at %s", next_digest.isoformat())

            if time.monotonic() >= next_run:
                sent = run_check(cfg, store, client, tg)
                log.info("check finished: sent=%d", sent)
                next_run = time.monotonic() + interval

            remaining = next_run - time.monotonic()
            timeouts = [20.0, max(1.0, remaining - 2)]
            if digest_enabled and next_digest is not None:
                until_digest = (next_digest - datetime.now(digest_tz)).total_seconds()
                timeouts.append(max(1.0, until_digest))
            poll_timeout = int(min(timeouts))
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
