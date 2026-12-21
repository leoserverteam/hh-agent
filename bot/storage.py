"""Хранилище увиденных вакансий (SQLite) — чтобы не слать дубли."""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone

from .hh import Vacancy

SCHEMA = """
CREATE TABLE IF NOT EXISTS vacancies (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    company TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL,
    score INTEGER NOT NULL DEFAULT 0,
    found_at TEXT NOT NULL,
    notified INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: str) -> None:
        directory = os.path.dirname(path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def seen(self, vacancy_id: str) -> bool:
        row = self.db.execute(
            "SELECT 1 FROM vacancies WHERE id = ?", (vacancy_id,)
        ).fetchone()
        return row is not None

    def mark(self, vacancy: Vacancy, score_value: int, notified: bool) -> None:
        self.db.execute(
            """
            INSERT INTO vacancies (id, title, company, url, score, found_at, notified)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                title = excluded.title,
                company = excluded.company,
                url = excluded.url,
                score = excluded.score,
                notified = MAX(vacancies.notified, excluded.notified)
            """,
            (
                vacancy.id,
                vacancy.title,
                vacancy.company,
                vacancy.url,
                score_value,
                _now(),
                1 if notified else 0,
            ),
        )
        self.db.commit()

    def get_meta(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self.db.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self.db.commit()

    def stats(self) -> dict[str, str]:
        total = self.db.execute("SELECT COUNT(*) FROM vacancies").fetchone()[0]
        notified = self.db.execute(
            "SELECT COUNT(*) FROM vacancies WHERE notified = 1"
        ).fetchone()[0]
        return {
            "total": str(total),
            "notified": str(notified),
            "last_check": self.get_meta("last_check") or "ещё не было",
        }
