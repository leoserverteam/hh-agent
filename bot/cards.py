"""Форматирование карточки вакансии для Telegram (HTML parse_mode)."""

from __future__ import annotations

import html

from .hh import Vacancy


def _esc(text: str) -> str:
    return html.escape(text or "", quote=False)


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
