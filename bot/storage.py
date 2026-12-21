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
    region TEXT NOT NULL DEFAULT '',
    salary TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    experience TEXT NOT NULL DEFAULT '',
    formats TEXT NOT NULL DEFAULT '',
    pub_date TEXT NOT NULL DEFAULT '',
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

# Колонки, добавленные после первых деплоев (миграция существующей базы).
MIGRATIONS = {
    "company": "TEXT NOT NULL DEFAULT ''",
    "region": "TEXT NOT NULL DEFAULT ''",
    "salary": "TEXT NOT NULL DEFAULT ''",
    "address": "TEXT NOT NULL DEFAULT ''",
    "experience": "TEXT NOT NULL DEFAULT ''",
    "formats": "TEXT NOT NULL DEFAULT ''",
    "pub_date": "TEXT NOT NULL DEFAULT ''",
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
                (id, title, company, region, salary, address, experience, formats,
                 pub_date, url, score, description, found_at, notified)
            VALUES
                (:id, :title, :company, :region, :salary, :address, :experience, :formats,
                 :pub_date, :url, :score, :description, :found_at, :notified)
            ON CONFLICT(id) DO UPDATE SET
                title = COALESCE(NULLIF(excluded.title, ''), vacancies.title),
                company = COALESCE(NULLIF(excluded.company, ''), vacancies.company),
                region = COALESCE(NULLIF(excluded.region, ''), vacancies.region),
                salary = COALESCE(NULLIF(excluded.salary, ''), vacancies.salary),
                address = COALESCE(NULLIF(excluded.address, ''), vacancies.address),
                experience = COALESCE(NULLIF(excluded.experience, ''), vacancies.experience),
                formats = COALESCE(NULLIF(excluded.formats, ''), vacancies.formats),
                pub_date = COALESCE(NULLIF(excluded.pub_date, ''), vacancies.pub_date),
                url = excluded.url,
                score = excluded.score,
                description = COALESCE(NULLIF(excluded.description, ''), vacancies.description),
                notified = MAX(vacancies.notified, excluded.notified)
            """,
            {
                "id": vacancy.id,
                "title": vacancy.title,
                "company": vacancy.company,
                "region": vacancy.region,
                "salary": vacancy.salary,
                "address": vacancy.address,
                "experience": vacancy.experience,
                "formats": vacancy.formats,
                "pub_date": vacancy.pub_date,
                "url": vacancy.url,
                "score": score_value,
                "description": vacancy.description,
                "found_at": _now(),
                "notified": 1 if notified else 0,
            },
        )
        self.db.commit()

    def update_details(self, vacancy: Vacancy) -> None:
        """Обновляет карточку вакансии данными со страницы (без письма и score)."""
        self.db.execute(
            """
            UPDATE vacancies SET
                title = COALESCE(NULLIF(:title, ''), title),
                company = COALESCE(NULLIF(:company, ''), company),
                region = COALESCE(NULLIF(:region, ''), region),
                salary = COALESCE(NULLIF(:salary, ''), salary),
                address = COALESCE(NULLIF(:address, ''), address),
                experience = COALESCE(NULLIF(:experience, ''), experience),
                formats = COALESCE(NULLIF(:formats, ''), formats),
                pub_date = COALESCE(NULLIF(:pub_date, ''), pub_date),
                description = COALESCE(NULLIF(:description, ''), description)
            WHERE id = :id
            """,
            {
                "id": vacancy.id,
                "title": vacancy.title,
                "company": vacancy.company,
                "region": vacancy.region,
                "salary": vacancy.salary,
                "address": vacancy.address,
                "experience": vacancy.experience,
                "formats": vacancy.formats,
                "pub_date": vacancy.pub_date,
                "description": vacancy.description,
            },
        )
        self.db.commit()

    def get(self, vacancy_id: str) -> Vacancy | None:
        row = self.db.execute(
            """
            SELECT id, title, url, company, region, salary, address, experience,
                   formats, pub_date, description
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
            region=row[4] or "",
            salary=row[5] or "",
            address=row[6] or "",
            experience=row[7] or "",
            formats=row[8] or "",
            pub_date=row[9] or "",
            description=row[10] or "",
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
