"""Форматирование карточек, подборок и писем для Telegram (HTML parse_mode)."""

from __future__ import annotations

import html

from .filters import is_remote
from .hh import Vacancy

MAX_MESSAGE = 4096

BUTTON_DIGEST = "📋 Подборка вакансий"
BUTTON_CHECK = "🔎 Проверить сейчас"
BUTTON_STATUS = "📊 Статус"


def _esc(text: str) -> str:
    return html.escape(text or "", quote=False)


def _short(text: str, limit: int) -> str:
    value = " ".join((text or "").split())
    if len(value) > limit:
        return value[: limit - 1].rstrip() + "…"
    return value


def main_keyboard() -> dict:
    """Постоянная клавиатура с кнопкой подборки и быстрыми действиями."""
    return {
        "keyboard": [
            [{"text": BUTTON_DIGEST}],
            [{"text": BUTTON_CHECK}, {"text": BUTTON_STATUS}],
        ],
        "resize_keyboard": True,
        "is_persistent": True,
    }


def letter_keyboard(vacancy_id: str) -> dict:
    return {
        "inline_keyboard": [
            [
                {
                    "text": "✍️ Написать письмо",
                    "callback_data": f"letter:{vacancy_id}",
                }
            ]
        ]
    }


def digest_keyboard(vacancy_ids: list[str]) -> dict:
    rows: list[list[dict]] = [
        [{"text": "🔄 Обновить подборку", "callback_data": "digest"}]
    ]
    letter_buttons = [
        {"text": f"✍️ Письмо {index}", "callback_data": f"letter:{vacancy_id}"}
        for index, vacancy_id in enumerate(vacancy_ids, start=1)
    ]
    for start in range(0, len(letter_buttons), 3):
        rows.append(letter_buttons[start : start + 3])
    return {"inline_keyboard": rows}


def format_digest(vacancies: list[Vacancy], date_label: str) -> str:
    header = f"📋 <b>Подборка вакансий на {_esc(date_label)}</b>\n" \
             f"Екатеринбург и удалёнка по России\n"
    entries: list[str] = []
    for index, vacancy in enumerate(vacancies, start=1):
        url = html.escape(vacancy.url, quote=True)
        title = _esc(_short(vacancy.title, 80))
        line = f'<b>{index}. <a href="{url}">{title}</a></b>'
        company = _short(vacancy.company, 55)
        if company:
            line += f" — {_esc(company)}"

        meta: list[str] = []
        if vacancy.salary:
            meta.append("💰 " + _esc(_short(vacancy.salary, 45)))
        location = vacancy.region or vacancy.address
        if location:
            meta.append("📍 " + _esc(_short(location, 40)))
        if is_remote(vacancy):
            meta.append("🌍 удалённо")
        if meta:
            line += "\n" + " · ".join(meta)
        entries.append(line)

    text = header + "\n" + "\n\n".join(entries)
    if len(text) > MAX_MESSAGE:
        # Запасной вариант: компактнее и без компании, чтобы точно влезло в лимит Telegram.
        compact = [header]
        for index, vacancy in enumerate(vacancies, start=1):
            url = html.escape(vacancy.url, quote=True)
            title = _esc(_short(vacancy.title, 70))
            loc = _short(vacancy.address or vacancy.region, 30)
            meta = " · ".join(
                part
                for part in (
                    _esc(loc),
                    "🌍 удалённо" if is_remote(vacancy) else "",
                )
                if part
            )
            compact.append(f'<b>{index}. <a href="{url}">{title}</a></b>' + (f" · {meta}" if meta else ""))
        text = "\n".join(compact)
    return text[:MAX_MESSAGE]


def format_vacancy(vacancy: Vacancy, matched: list[dict]) -> str:
    lines = [f"🎯 <b>{_esc(vacancy.title)}</b>"]
    if vacancy.company:
        lines.append(f"🏢 {_esc(vacancy.company)}")
    if vacancy.salary:
        lines.append(f"💰 {_esc(vacancy.salary)}")
    location = vacancy.address or vacancy.region
    if location:
        lines.append(f"📍 {_esc(location)}")

    experience = " ".join(vacancy.experience.split())
    work_format = " ".join(vacancy.formats.split())
    conditions = " · ".join(part for part in (experience, work_format) if part)
    if conditions:
        lines.append(f"🧭 {_esc(conditions)}")

    if matched:
        labels = [skill["label"] for skill in matched][:6]
        lines.append(f"🛠 {_esc(' · '.join(labels))}")
    if vacancy.created:
        lines.append(f"🗓 создана {_esc(vacancy.created)}")

    url = html.escape(vacancy.url, quote=True)
    lines.append(f'<a href="{url}">Открыть вакансию</a>')
    return "\n".join(lines)


def format_letter(vacancy: Vacancy, letter: str) -> str:
    header = f"✍️ <b>Сопроводительное письмо</b>\n🎯 {_esc(vacancy.title)}"
    if vacancy.company:
        header += f" — {_esc(vacancy.company)}"
    url = html.escape(vacancy.url, quote=True)
    footer = f'\n\n<a href="{url}">Открыть вакансию</a>'

    body = _esc(letter.strip())
    available = MAX_MESSAGE - len(header) - len(footer) - 2
    if len(body) > available:
        body = body[: max(0, available - 1)].rstrip() + "…"
    return f"{header}\n\n{body}{footer}"
