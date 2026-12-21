"""Фильтрация и оценка вакансий под резюме (DevOps / Infrastructure Engineer, Екатеринбург)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .hh import Vacancy


def _contains_any(text: str, needles: list[str]) -> str | None:
    for needle in needles:
        if needle and needle.lower() in text:
            return needle
    return None


def title_ok(vacancy: Vacancy, cfg: dict) -> bool:
    title = vacancy.title.lower()
    if _contains_any(title, cfg.get("title_deny", [])):
        return False
    return _contains_any(title, cfg.get("title_allow", [])) is not None


def geo_ok(vacancy: Vacancy, cfg: dict) -> bool:
    """Проверяет разрешённую локацию (адрес со страницы, иначе регион из RSS)."""
    location = (vacancy.address or vacancy.region or "").lower()
    if not location:
        return True
    allowed = cfg.get("allowed_location", [])
    return _contains_any(location, allowed) is not None


REMOTE_TOKENS = ("удалён", "удален", "remote", "дистанц")


def is_remote(vacancy: Vacancy) -> bool:
    """Удалённый формат по блоку «Формат работы» со страницы вакансии."""
    return _contains_any((vacancy.formats or "").lower(), list(REMOTE_TOKENS)) is not None


def location_ok(vacancy: Vacancy, cfg: dict) -> bool:
    """Екатеринбург/Свердловская область в любом формате или удалёнка из любого города."""
    if is_remote(vacancy):
        return True
    return geo_ok(vacancy, cfg)


def denied_keywords(vacancy: Vacancy, cfg: dict) -> bool:
    haystack = f"{vacancy.address} {vacancy.description}".lower()
    return _contains_any(haystack, cfg.get("deny_keywords", [])) is not None


def score(vacancy: Vacancy, cfg: dict) -> tuple[int, list[dict]]:
    """Возвращает (сумма весов совпавших навыков, список совпавших навыков)."""
    text = f"{vacancy.title} {vacancy.description}".lower()
    matched = [skill for skill in cfg.get("skills", []) if skill["key"] in text]
    total = sum(skill["weight"] for skill in matched)
    return total, matched


def parse_pub_date(value: str) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def is_fresh(vacancy: Vacancy, days: int, now: datetime | None = None) -> bool:
    dt = parse_pub_date(vacancy.pub_date)
    if dt is None:
        return False
    now = now or datetime.now(timezone.utc)
    return now - dt <= timedelta(days=days)
