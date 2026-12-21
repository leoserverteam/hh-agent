import sqlite3
import tempfile
import unittest
from pathlib import Path

from bot.app import handle_letter_request, handle_update
from bot.cards import format_letter, letter_keyboard
from bot.hh import Vacancy
from bot.llm import LLMError, LLMLimitError
from bot.storage import Store


def make_vacancy(**kwargs) -> Vacancy:
    defaults = dict(
        id="555",
        title="Инженер Linux",
        url="https://hh.ru/vacancy/555",
        company="Айтими",
        salary="от 120 000 ₽",
        address="Екатеринбург, ул. Мамина-Сибиряка",
        description="Linux, Docker Compose, GitLab CI/CD, Nginx, PostgreSQL.",
    )
    defaults.update(kwargs)
    return Vacancy(**defaults)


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


class FakeClient:
    def __init__(self, details=None):
        self.details = details
        self.calls = 0

    def fetch_details(self, vacancy):
        self.calls += 1
        if self.details:
            for key, value in self.details.items():
                setattr(vacancy, key, value)


class FakeGenerator:
    def __init__(self, letter="Готовое письмо", error=None):
        self.letter = letter
        self.error = error
        self.calls = 0

    def generate(self, vacancy):
        self.calls += 1
        if self.error:
            raise self.error
        return self.letter


class StorageTests(unittest.TestCase):
    def test_stores_details_letter_and_stats(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(str(Path(tmp) / "hh.db"))
            try:
                vacancy = make_vacancy()
                self.assertIsNone(store.get(vacancy.id))
                store.mark(vacancy, 12, notified=True)
                loaded = store.get(vacancy.id)
                self.assertEqual(loaded.title, "Инженер Linux")
                self.assertEqual(loaded.company, "Айтими")
                self.assertEqual(loaded.salary, "от 120 000 ₽")
                self.assertEqual(loaded.address, "Екатеринбург, ул. Мамина-Сибиряка")
                self.assertEqual(loaded.description, vacancy.description)
                self.assertIsNone(store.get_letter(vacancy.id))

                store.set_letter(vacancy.id, "Текст письма")
                self.assertEqual(store.get_letter(vacancy.id), "Текст письма")
                stats = store.stats()
                self.assertEqual(stats["total"], "1")
                self.assertEqual(stats["notified"], "1")
                self.assertEqual(stats["letters"], "1")
            finally:
                store.close()

    def test_migrates_old_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "old.db")
            conn = sqlite3.connect(path)
            conn.executescript(
                """
                CREATE TABLE vacancies (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    company TEXT NOT NULL DEFAULT '',
                    url TEXT NOT NULL,
                    score INTEGER NOT NULL DEFAULT 0,
                    found_at TEXT NOT NULL,
                    notified INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                INSERT INTO vacancies VALUES ('1', 'Старая', 'К', 'https://hh.ru/vacancy/1', 6, '2026-01-01', 1);
                """
            )
            conn.commit()
            conn.close()

            store = Store(path)
            try:
                old = store.get("1")
                self.assertEqual(old.title, "Старая")
                self.assertEqual(old.description, "")
                self.assertEqual(old.salary, "")
                self.assertIsNone(store.get_letter("1"))

                store.mark(make_vacancy(), 10, notified=True)
                store.set_letter("1", "Письмо")
                self.assertEqual(store.get_letter("1"), "Письмо")
            finally:
                store.close()


class LetterFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(str(Path(self.tmp.name) / "hh.db"))
        self.vacancy = make_vacancy()
        self.store.mark(self.vacancy, 10, notified=True)
        self.tg = FakeTG()

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_generates_sends_and_caches_letter(self):
        generator = FakeGenerator("Уважайте Linux... то есть здравствуйте!")
        ok = handle_letter_request(
            self.store, FakeClient(), self.tg, generator, self.vacancy.id, "cb1"
        )
        self.assertTrue(ok)
        self.assertEqual(generator.calls, 1)
        self.assertEqual(len(self.tg.messages), 1)
        text = self.tg.messages[0]["text"]
        self.assertIn("Сопроводительное письмо", text)
        self.assertIn("Инженер Linux", text)
        self.assertIn("Уважайте Linux", text)
        self.assertIn("https://hh.ru/vacancy/555", text)
        self.assertEqual(self.tg.answers[0]["id"], "cb1")
        self.assertEqual(self.store.get_letter(self.vacancy.id), generator.letter)

        second = handle_letter_request(
            self.store, FakeClient(), self.tg, generator, self.vacancy.id, "cb2"
        )
        self.assertTrue(second)
        self.assertEqual(generator.calls, 1)
        self.assertEqual(len(self.tg.messages), 2)

    def test_limit_error_sends_warning_and_does_not_cache(self):
        generator = FakeGenerator(error=LLMLimitError("Free usage limit reached"))
        ok = handle_letter_request(
            self.store, FakeClient(), self.tg, generator, self.vacancy.id, "cb1"
        )
        self.assertFalse(ok)
        self.assertIn("лимит", self.tg.messages[0]["text"])
        self.assertIsNone(self.store.get_letter(self.vacancy.id))

    def test_generic_error_is_escaped(self):
        generator = FakeGenerator(error=LLMError("сбой <провайдера> & сети"))
        handle_letter_request(
            self.store, FakeClient(), self.tg, generator, self.vacancy.id, "cb1"
        )
        self.assertIn("сбой &lt;провайдера&gt; &amp; сети", self.tg.messages[0]["text"])

    def test_fetches_details_if_description_missing(self):
        v = make_vacancy(id="777", description="")
        self.store.mark(v, 10, notified=True)
        client = FakeClient({"description": "Linux, Docker, Nginx"})
        generator = FakeGenerator()
        ok = handle_letter_request(
            self.store, client, self.tg, generator, "777", "cb1"
        )
        self.assertTrue(ok)
        self.assertEqual(client.calls, 1)
        self.assertEqual(generator.calls, 1)

    def test_unknown_vacancy_alert(self):
        ok = handle_letter_request(
            self.store, FakeClient(), self.tg, FakeGenerator(), "999", "cb1"
        )
        self.assertFalse(ok)
        self.assertEqual(self.tg.messages, [])
        self.assertTrue(self.tg.answers[0]["show_alert"])

    def test_callback_update_is_routed_for_allowed_chat(self):
        generator = FakeGenerator()
        update = {
            "update_id": 1,
            "callback_query": {
                "id": "cb1",
                "data": f"letter:{self.vacancy.id}",
                "message": {"chat": {"id": 100}},
            },
        }
        ran_check = handle_update(
            {}, self.store, FakeClient(), self.tg, generator, update, "100"
        )
        self.assertFalse(ran_check)
        self.assertEqual(generator.calls, 1)
        self.assertEqual(len(self.tg.messages), 1)

        generator2 = FakeGenerator()
        update["callback_query"]["message"]["chat"]["id"] = 200
        handle_update({}, self.store, FakeClient(), self.tg, generator2, update, "100")
        self.assertEqual(generator2.calls, 0)
        self.assertEqual(len(self.tg.messages), 1)

    def test_letter_format_escapes_and_fits_limit(self):
        vacancy = make_vacancy(title="DevOps <инженер>", company="A & B")
        text = format_letter(vacancy, "я" * 10000)
        self.assertIn("DevOps &lt;инженер&gt;", text)
        self.assertIn("A &amp; B", text)
        self.assertLessEqual(len(text), 4096)
        self.assertTrue(text.endswith("</a>"))

    def test_letter_keyboard(self):
        keyboard = letter_keyboard("555")
        button = keyboard["inline_keyboard"][0][0]
        self.assertEqual(button["callback_data"], "letter:555")
        self.assertIn("письмо", button["text"])


if __name__ == "__main__":
    unittest.main()
