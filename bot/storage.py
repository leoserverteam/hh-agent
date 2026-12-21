"""Хранилище увиденных вакансий и писем (SQLite) — чтобы не слать дубли."""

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
    salary TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL,
    score INTEGER NOT NULL DEFAULT 0,
    description TEXT NOT NULL DEFAULT '',
    letter TEXT NOT NULL DEFAULT '',
    found_at TEXT NOT NULL,
    notified INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

# Колонки, добавленные после первого деплоя (миграция существующей базы).
MIGRATIONS = {
    "company": "TEXT NOT NULL DEFAULT ''",
    "salary": "TEXT NOT NULL DEFAULT ''",
    "address": "TEXT NOT NULL DEFAULT ''",
    "description": "TEXT NOT NULL DEFAULT ''",
    "letter": "TEXT NOT NULL DEFAULT ''",
}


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
        self._migrate()
        self.db.commit()

    def _migrate(self) -> None:
        columns = {
            row[1] for row in self.db.execute("PRAGMA table_info(vacancies)").fetchall()
        }
        for name, definition in MIGRATIONS.items():
            if name not in columns:
                self.db.execute(
                    f"ALTER TABLE vacancies ADD COLUMN {name} {definition}"
                )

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
            INSERT INTO vacancies
                (id, title, company, salary, address, url, score,
                 description, found_at, notified)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                title = excluded.title,
                company = CASE WHEN excluded.company != ''
                    THEN excluded.company ELSE vacancies.company END,
                salary = CASE WHEN excluded.salary != ''
                    THEN excluded.salary ELSE vacancies.salary END,
                address = CASE WHEN excluded.address != ''
                    THEN excluded.address ELSE vacancies.address END,
                url = excluded.url,
                score = excluded.score,
                description = CASE WHEN excluded.description != ''
                    THEN excluded.description ELSE vacancies.description END,
                notified = MAX(vacancies.notified, excluded.notified)
            """,
            (
                vacancy.id,
                vacancy.title,
                vacancy.company,
                vacancy.salary,
                vacancy.address,
                vacancy.url,
                score_value,
                vacancy.description,
                _now(),
                1 if notified else 0,
            ),
        )
        self.db.commit()

    def update_details(self, vacancy: Vacancy) -> None:
        """Обновляет карточку вакансии данными со страницы (без письма и score)."""
        self.db.execute(
            """
            UPDATE vacancies SET
                company = CASE WHEN ? != '' THEN ? ELSE company END,
                salary = CASE WHEN ? != '' THEN ? ELSE salary END,
                address = CASE WHEN ? != '' THEN ? ELSE address END,
                description = CASE WHEN ? != '' THEN ? ELSE description END
            WHERE id = ?
            """,
            (
                vacancy.company,
                vacancy.company,
                vacancy.salary,
                vacancy.salary,
                vacancy.address,
                vacancy.address,
                vacancy.description,
                vacancy.description,
                vacancy.id,
            ),
        )
        self.db.commit()

    def get(self, vacancy_id: str) -> Vacancy | None:
        row = self.db.execute(
            """
            SELECT id, title, url, company, address, salary, description
            FROM vacancies WHERE id = ?
            """,
            (vacancy_id,),
        ).fetchone()
        if row is None:
            return None
        return Vacancy(
            id=row[0],
            title=row[1],
            url=row[2],
            company=row[3] or "",
            address=row[4] or "",
            salary=row[5] or "",
            description=row[6] or "",
        )

    def get_letter(self, vacancy_id: str) -> str | None:
        row = self.db.execute(
            "SELECT letter FROM vacancies WHERE id = ?", (vacancy_id,)
        ).fetchone()
        if row is None or not row[0]:
            return None
        return row[0]

    def set_letter(self, vacancy_id: str, letter: str) -> None:
        self.db.execute(
            "UPDATE vacancies SET letter = ? WHERE id = ?", (letter, vacancy_id)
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
        letters = self.db.execute(
            "SELECT COUNT(*) FROM vacancies WHERE letter != ''"
        ).fetchone()[0]
        return {
            "total": str(total),
            "notified": str(notified),
            "letters": str(letters),
            "last_check": self.get_meta("last_check") or "ещё не было",
        }
