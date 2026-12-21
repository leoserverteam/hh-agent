import json
import unittest
from datetime import datetime, timezone
from pathlib import Path

from bot.cards import format_vacancy
from bot.filters import denied_keywords, geo_ok, is_remote, is_fresh, location_ok, score, title_ok
from bot.hh import Vacancy

CONFIG = json.loads(
    (Path(__file__).resolve().parent.parent / "config.json").read_text(encoding="utf-8")
)


def vacancy(**kwargs) -> Vacancy:
    defaults = dict(
        id="1",
        title="DevOps-инженер",
        url="https://hh.ru/vacancy/1",
        company="Компания",
        region="Екатеринбург",
        salary="",
        created="21.12.2026",
        pub_date="2026-12-21T14:00:00+03:00",
    )
    defaults.update(kwargs)
    return Vacancy(**defaults)


class TitleFilterTests(unittest.TestCase):
    def test_relevant_titles_pass(self):
        for title in [
            "DevOps-инженер",
            "Инженер Linux",
            "Системный инженер (инфраструктурные проекты)",
            "Системный администратор Linux (офис)",
            "Ведущий инженер сопровождения инфраструктуры (SRE)",
        ]:
            with self.subTest(title=title):
                self.assertTrue(title_ok(vacancy(title=title), CONFIG))

    def test_irrelevant_titles_are_rejected(self):
        for title in [
            "Менеджер по продажам",
            "Инженер-конструктор",
            "Сетевой инженер",
            "Системный администратор",
            "Специалист по ручному тестированию",
        ]:
            with self.subTest(title=title):
                self.assertFalse(title_ok(vacancy(title=title), CONFIG))


class GeoAndDenyTests(unittest.TestCase):
    def test_other_city_rejected(self):
        v = vacancy(address="Москва, ул. Тверская")
        self.assertFalse(geo_ok(v, CONFIG))

    def test_yekaterinburg_or_unknown_allowed(self):
        self.assertTrue(geo_ok(vacancy(address="Екатеринбург, ул. Ленина"), CONFIG))
        self.assertTrue(geo_ok(vacancy(address=""), CONFIG))

    def test_empty_address_uses_region(self):
        self.assertFalse(geo_ok(vacancy(address="", region="Москва"), CONFIG))
        self.assertTrue(geo_ok(vacancy(address="", region="Екатеринбург"), CONFIG))

    def test_moscow_remote_is_allowed(self):
        v = vacancy(
            address="Москва, ул. Тверская",
            region="Москва",
            formats="Формат работы: удалённо\nОформление: Трудовой договор",
        )
        self.assertTrue(is_remote(v))
        self.assertTrue(location_ok(v, CONFIG))
        self.assertFalse(geo_ok(v, CONFIG))

    def test_moscow_office_is_rejected(self):
        v = vacancy(
            address="Москва, ул. Тверская",
            region="Москва",
            formats="Формат работы: на месте работодателя",
        )
        self.assertFalse(is_remote(v))
        self.assertFalse(location_ok(v, CONFIG))

    def test_elabuga_denied(self):
        v = vacancy(address="Елабужский район, ОЭЗ Алабуга")
        self.assertTrue(denied_keywords(v, CONFIG))


class ScoreTests(unittest.TestCase):
    def test_devops_description_scores(self):
        v = vacancy(
            description="Linux, Docker Compose, GitLab CI/CD, Nginx, PostgreSQL, Ansible"
        )
        total, matched = score(v, CONFIG)
        self.assertGreaterEqual(total, CONFIG["min_score"])
        keys = {skill["key"] for skill in matched}
        self.assertTrue({"linux", "docker", "gitlab", "ci/cd", "nginx", "postgresql"} <= keys)

    def test_empty_description_title_only(self):
        total, matched = score(vacancy(title="Инженер Linux"), CONFIG)
        self.assertEqual(total, 3)
        self.assertEqual([skill["label"] for skill in matched], ["Linux"])

    def test_unrelated_text_scores_zero(self):
        v = vacancy(title="Менеджер", description="продажи и отчёты")
        total, _ = score(v, CONFIG)
        self.assertEqual(total, 0)


class FreshnessTests(unittest.TestCase):
    def test_fresh_and_stale(self):
        now = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
        fresh = vacancy(pub_date="2026-12-21T10:00:00+03:00")
        stale = vacancy(pub_date="2026-12-10T10:00:00+03:00")
        self.assertTrue(is_fresh(fresh, 2, now))
        self.assertFalse(is_fresh(stale, 2, now))
        self.assertFalse(is_fresh(vacancy(pub_date=""), 2, now))


class CardTests(unittest.TestCase):
    def test_card_contains_escaped_fields_and_link(self):
        v = vacancy(
            title="DevOps <инженер>",
            salary="от 100 000 ₽",
            address="Екатеринбург, ул. Ленина",
            experience="1–3 года",
            formats="Оформление:\nТрудовой договор",
        )
        matched = [{"key": "linux", "label": "Linux", "weight": 3}]
        text = format_vacancy(v, matched)
        self.assertIn("DevOps &lt;инженер&gt;", text)
        self.assertIn("Компания", text)
        self.assertIn("от 100 000 ₽", text)
        self.assertIn("Екатеринбург, ул. Ленина", text)
        self.assertIn("1–3 года · Оформление: Трудовой договор", text)
        self.assertIn("🛠 Linux", text)
        self.assertIn('<a href="https://hh.ru/vacancy/1">', text)
        self.assertLess(len(text), 4096)


if __name__ == "__main__":
    unittest.main()
