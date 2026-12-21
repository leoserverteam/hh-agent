import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from bot.app import (
    collect_digest,
    digest_timezone,
    handle_update,
    next_digest_at,
    search_scopes,
)
from bot.cards import (
    BUTTON_DIGEST,
    digest_keyboard,
    format_digest,
    main_keyboard,
)
from bot.config import load_config
from bot.hh import Vacancy
from bot.storage import Store

DESC = "Linux Docker Compose Docker GitLab CI/CD Nginx PostgreSQL Kubernetes Ansible"


class FakeTG:
    def __init__(self):
        self.messages = []
        self.answers = []

    def send_message(self, text, disable_notification=False, reply_markup=None):
        self.messages.append(
            {"text": text, "reply_markup": reply_markup, "silent": disable_notification}
        )
        return True

    def answer_callback_query(self, callback_query_id, text="", show_alert=False):
        self.answers.append(
            {"id": callback_query_id, "text": text, "show_alert": show_alert}
        )
        return True


class FakeGenerator:
    def generate(self, vacancy):
        raise AssertionError("LLM не должен вызываться в тестах подборки")


class FakeHH:
    def __init__(self):
        self.items: dict[tuple[str, bool], list[Vacancy]] = {}
        self.details: dict[str, dict] = {}
        self.rss_calls = []
        self.detail_calls = []

    def add(self, area: str, remote: bool, vacancy: Vacancy, details: dict) -> None:
        self.items.setdefault((area, remote), []).append(vacancy)
        self.details[vacancy.id] = details

    def fetch_rss(self, query, area="3", remote=False, schedule="remote"):
        self.rss_calls.append((query, area, remote, schedule))
        return [replace(v) for v in self.items.get((area, remote), [])]

    def fetch_details(self, vacancy):
        self.detail_calls.append(vacancy.id)
        for key, value in self.details.get(vacancy.id, {}).items():
            setattr(vacancy, key, value)


def make_item(
    vacancy_id: str,
    title: str,
    region: str,
    pub_date: str,
    formats: str,
    address: str,
) -> tuple[Vacancy, dict]:
    vacancy = Vacancy(
        id=vacancy_id,
        title=title,
        url=f"https://hh.ru/vacancy/{vacancy_id}",
        company=f"Компания {vacancy_id}",
        region=region,
        salary="от 200 000 ₽",
        pub_date=pub_date,
    )
    details = {
        "description": DESC,
        "address": address,
        "experience": "1–3 года",
        "formats": formats,
    }
    return vacancy, details


def build_populated_fake() -> FakeHH:
    hh = FakeHH()
    hh.add(
        "113",
        True,
        *make_item(
            "office", "DevOps-инженер (офис)", "Москва", "2026-12-21T12:00:00+05:00",
            "Формат работы: на месте работодателя", "Москва, ул. Тверская",
        ),
    )
    remote_times = ["11:50", "11:40", "11:30"]
    for index, time_part in enumerate(remote_times, start=1):
        hh.add(
            "113",
            True,
            *make_item(
                f"remote{index}",
                f"DevOps-инженер удалённо {index}",
                "Москва",
                f"2026-12-21T{time_part}:00+05:00",
                "Формат работы: удалённо",
                "Москва",
            ),
        )
    for index in range(1, 9):
        minute = 21 - index  # ekb1 = 10:20, ..., ekb8 = 10:13
        hh.add(
            "3",
            False,
            *make_item(
                f"ekb{index}",
                f"DevOps-инженер Екатеринбург {index}",
                "Екатеринбург",
                f"2026-12-21T10:{minute:02d}:00+05:00",
                "Формат работы: офис",
                "Екатеринбург, ул. Ленина",
            ),
        )
    return hh


class ScopeAndScheduleTests(unittest.TestCase):
    def test_search_scopes_include_remote_russia(self):
        cfg = load_config()
        self.assertEqual(search_scopes(cfg), [("3", False), ("113", True)])

    def test_search_scopes_can_disable_remote(self):
        cfg = load_config()
        cfg["remote_search"]["enabled"] = False
        self.assertEqual(search_scopes(cfg), [("3", False)])

    def test_next_digest_at(self):
        tz = digest_timezone(load_config())
        before = datetime(2026, 12, 21, 11, 30, tzinfo=tz)
        self.assertEqual(next_digest_at(before, 12, 0), datetime(2026, 12, 21, 12, 0, tzinfo=tz))

        exact = datetime(2026, 12, 21, 12, 0, tzinfo=tz)
        self.assertEqual(next_digest_at(exact, 12, 0), datetime(2026, 12, 22, 12, 0, tzinfo=tz))

        after = datetime(2026, 12, 21, 17, 0, tzinfo=tz)
        self.assertEqual(next_digest_at(after, 12, 0), datetime(2026, 12, 22, 12, 0, tzinfo=tz))

    def test_digest_timezone_is_utc_plus_5(self):
        tz = digest_timezone(load_config())
        now = datetime(2026, 12, 21, 12, 0, tzinfo=tz)
        self.assertEqual(now.utcoffset(), timedelta(hours=5))


class DigestBuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(str(Path(self.tmp.name) / "hh.db"))
        self.cfg = load_config()
        self.cfg["queries"] = ["DevOps"]
        self.cfg["digest"]["size"] = 10

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_top10_includes_remote_moscow_and_excludes_office_and_oldest(self):
        hh = build_populated_fake()
        result = collect_digest(self.cfg, self.store, hh)

        self.assertEqual(len(result), 10)
        ids = [vacancy.id for vacancy in result]
        self.assertTrue({"remote1", "remote2", "remote3"} <= set(ids))
        self.assertNotIn("office", ids)
        self.assertNotIn("ekb8", ids)
        self.assertEqual(ids[0], "remote1")
        self.assertEqual(
            [(query, area, remote) for query, area, remote, _ in hh.rss_calls],
            [("DevOps", "3", False), ("DevOps", "113", True)],
        )
        self.assertIn("office", hh.detail_calls)

        for vacancy in result:
            cached = self.store.get(vacancy.id)
            self.assertIsNotNone(cached)
            self.assertEqual(cached.description, DESC)
            self.assertTrue(cached.formats)
        self.assertTrue(self.store.seen("office"))
        office = self.store.get("office")
        self.assertIsNotNone(office)
        self.assertIn("на месте работодателя", office.formats)
        # Не взятая в топ новая вакансия остаётся невиденной — её пришлёт обычная проверка.
        self.assertFalse(self.store.seen("ekb8"))
        self.assertEqual(self.store.stats()["notified"], "10")
        remote = self.store.get("remote1")
        self.assertIn("удалённо", remote.formats)
        self.assertIn("Москва", remote.region)

    def test_cached_details_are_reused_on_next_digest(self):
        hh = FakeHH()
        hh.add(
            "3",
            False,
            *make_item(
                "ekb", "DevOps-инженер", "Екатеринбург", "2026-12-21T10:00:00+05:00",
                "Формат работы: офис", "Екатеринбург, ул. Ленина",
            ),
        )
        hh.add(
            "113",
            True,
            *make_item(
                "remote", "DevOps-инженер удалённо", "Москва", "2026-12-21T11:00:00+05:00",
                "Формат работы: удалённо", "Москва",
            ),
        )
        first = collect_digest(self.cfg, self.store, hh)
        self.assertEqual([v.id for v in first], ["remote", "ekb"])
        self.assertEqual(sorted(hh.detail_calls), ["ekb", "remote"])

        second = collect_digest(self.cfg, self.store, hh)
        self.assertEqual([v.id for v in second], ["remote", "ekb"])
        self.assertEqual(sorted(hh.detail_calls), ["ekb", "remote"])

    def test_rejected_vacancy_is_not_refetched_by_next_digest(self):
        hh = FakeHH()
        hh.add(
            "113",
            True,
            *make_item(
                "moscow-office", "DevOps-инженер (офис)", "Москва",
                "2026-12-21T11:00:00+05:00",
                "Формат работы: на месте работодателя", "Москва, ул. Тверская",
            ),
        )
        hh.add(
            "3",
            False,
            *make_item(
                "ekb", "DevOps-инженер Екатеринбург", "Екатеринбург",
                "2026-12-21T10:00:00+05:00",
                "Формат работы: офис", "Екатеринбург, ул. Ленина",
            ),
        )
        first = collect_digest(self.cfg, self.store, hh)
        self.assertEqual([v.id for v in first], ["ekb"])
        self.assertEqual(sorted(hh.detail_calls), ["ekb", "moscow-office"])

        second = collect_digest(self.cfg, self.store, hh)
        self.assertEqual([v.id for v in second], ["ekb"])
        self.assertEqual(sorted(hh.detail_calls), ["ekb", "moscow-office"])

    def test_button_and_callback_route_to_digest(self):
        hh = build_populated_fake()
        tg = FakeTG()
        update = {
            "update_id": 1,
            "message": {"chat": {"id": 100}, "text": BUTTON_DIGEST},
        }
        handle_update(
            self.cfg, self.store, hh, tg, FakeGenerator(), update, "100"
        )
        self.assertEqual(len(tg.messages), 2)
        self.assertIn("Собираю подборку", tg.messages[0]["text"])
        digest = tg.messages[1]
        self.assertIn("Подборка вакансий на", digest["text"])
        self.assertIn("🌍 удалённо", digest["text"])
        self.assertIn("Москва", digest["text"])
        self.assertLessEqual(len(digest["text"]), 4096)

        keyboard = digest["reply_markup"]
        callbacks = [
            button["callback_data"]
            for row in keyboard["inline_keyboard"]
            for button in row
        ]
        self.assertEqual(callbacks[0], "digest")
        self.assertEqual(len([c for c in callbacks if c.startswith("letter:")]), 10)
        self.assertIn("letter:remote1", callbacks)

        tg2 = FakeTG()
        callback_update = {
            "update_id": 2,
            "callback_query": {
                "id": "cb-digest",
                "data": "digest",
                "message": {"chat": {"id": 100}},
            },
        }
        handle_update(
            self.cfg, self.store, hh, tg2, FakeGenerator(), callback_update, "100"
        )
        self.assertEqual(tg2.answers[0]["id"], "cb-digest")
        self.assertEqual(len(tg2.messages), 2)
        self.assertIn("Подборка вакансий", tg2.messages[1]["text"])


class DigestFormattingTests(unittest.TestCase):
    def test_format_digest_and_keyboard(self):
        vacancies = []
        for index in range(10):
            remote = index % 2 == 0
            vacancies.append(
                Vacancy(
                    id=str(index),
                    title=f"DevOps <инженер> {index}",
                    url=f"https://hh.ru/vacancy/{index}",
                    company="Компания & Ко",
                    region="Москва" if remote else "Екатеринбург",
                    salary="от 150 000 ₽",
                    formats="Формат работы: удалённо" if remote else "Формат работы: офис",
                )
            )
        text = format_digest(vacancies, "21.12.2026")
        self.assertIn("Подборка вакансий на 21.12.2026", text)
        self.assertIn("DevOps &lt;инженер&gt;", text)
        self.assertIn("Компания &amp; Ко", text)
        self.assertIn("🌍 удалённо", text)
        self.assertIn("https://hh.ru/vacancy/0", text)
        self.assertLessEqual(len(text), 4096)

        keyboard = digest_keyboard([str(i) for i in range(10)])
        flat = [button for row in keyboard["inline_keyboard"] for button in row]
        self.assertEqual(flat[0]["callback_data"], "digest")
        self.assertEqual(len(flat), 11)
        self.assertEqual(flat[1]["callback_data"], "letter:0")
        self.assertEqual(flat[-1]["callback_data"], "letter:9")

    def test_main_keyboard_has_digest_button(self):
        keyboard = main_keyboard()
        labels = [button["text"] for row in keyboard["keyboard"] for button in row]
        self.assertIn(BUTTON_DIGEST, labels)
        self.assertTrue(keyboard["is_persistent"])
        self.assertTrue(keyboard["resize_keyboard"])


if __name__ == "__main__":
    unittest.main()
