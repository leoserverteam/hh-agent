import unittest
from unittest.mock import patch

from bot.hh import HHClient, parse_rss, parse_vacancy_page

RSS_FIXTURE = """<?xml version='1.0' encoding='utf-8'?>
<rss version="2.0"><channel><title>HeadHunter Vacancy</title>
<item>
  <pubDate>2026-12-21T14:05:55.729+03:00</pubDate>
  <title>DevOps-инженер &amp; SRE</title>
  <link>https://hh.ru/vacancy/140318806</link>
  <guid isPermaLink="true">https://hh.ru/vacancy/140318806</guid>
  <description><![CDATA[<p>Вакансия компании: МетТрансТерминал</p>
  <p>Создана: 21.12.2026</p>
  <p>Регион: Екатеринбург</p>
  <p>Предполагаемый уровень месячного дохода: от 100 000 ₽</p>]]></description>
</item>
<item>
  <pubDate>2026-12-20T10:00:00+03:00</pubDate>
  <title>Системный инженер</title>
  <link>https://hh.ru/vacancy/999</link>
  <description><![CDATA[<p>Вакансия компании: Ромашка</p>
  <p>Создана: 20.12.2026</p>
  <p>Регион: Екатеринбург</p>
  <p>Предполагаемый уровень месячного дохода: не указан</p>]]></description>
</item>
<item>
  <title>Без ссылки</title>
  <link>https://hh.ru/other</link>
  <description><![CDATA[<p>мусор</p>]]></description>
</item>
</channel></rss>
"""

PAGE_FIXTURE = """
<html><body>
<h1 data-qa="vacancy-title">DevOps-инженер</h1>
<div data-qa="vacancy-company-name">ООО МетТрансТерминал</div>
<div data-qa="vacancy-salary">от 100 000 ₽ на руки</div>
<div data-qa="vacancy-experience">1–3 года</div>
<div data-qa="vacancy-hiring-formats">Оформление:<br>Трудовой договор</div>
<div data-qa="work-formats-text">Формат работы: удалённо</div>
<div data-qa="vacancy-view-raw-address">Екатеринбург, ул. Машиностроителей, 19</div>
<div data-qa="vacancy-description">
  <p>Чем предстоит заниматься</p>
  <ul><li>Автоматизация CI/CD (GitLab CI/CD)</li><li>Linux, Docker, Nginx</li></ul>
  <p>Требования:<br>Опыт работы с PostgreSQL и Ansible</p>
  <div>Хвост описания</div>
</div>
<div data-qa="vacancy-description-extra">Это не должно попасть в описание</div>
<div>Похожие вакансии</div>
</body></html>
"""


class ParseRssTests(unittest.TestCase):
    def test_parses_items_and_skips_garbage(self):
        vacancies = parse_rss(RSS_FIXTURE)
        self.assertEqual(len(vacancies), 2)

        first = vacancies[0]
        self.assertEqual(first.id, "140318806")
        self.assertEqual(first.url, "https://hh.ru/vacancy/140318806")
        self.assertEqual(first.title, "DevOps-инженер & SRE")
        self.assertEqual(first.company, "МетТрансТерминал")
        self.assertEqual(first.region, "Екатеринбург")
        self.assertEqual(first.salary, "от 100 000 ₽")
        self.assertEqual(first.created, "21.12.2026")
        self.assertEqual(first.pub_date, "2026-12-21T14:05:55.729+03:00")

    def test_missing_salary_is_empty(self):
        vacancies = parse_rss(RSS_FIXTURE)
        self.assertEqual(vacancies[1].salary, "")

    def test_broken_xml_returns_empty_list(self):
        self.assertEqual(parse_rss("<rss><channel>"), [])


class ParsePageTests(unittest.TestCase):
    def test_extracts_fields(self):
        details = parse_vacancy_page(PAGE_FIXTURE)
        self.assertEqual(details["title"], "DevOps-инженер")
        self.assertEqual(details["company"], "ООО МетТрансТерминал")
        self.assertIn("от 100 000", details["salary"])
        self.assertEqual(details["experience"], "1–3 года")
        self.assertIn("Трудовой договор", details["formats"])
        self.assertIn("Формат работы: удалённо", details["formats"])
        self.assertIn("Машиностроителей", details["address"])

    def test_description_stops_at_element_end_and_keeps_void_tags(self):
        details = parse_vacancy_page(PAGE_FIXTURE)
        description = details["description"]
        self.assertIn("GitLab CI/CD", description)
        self.assertIn("Linux, Docker, Nginx", description)
        self.assertIn("Требования:", description)
        self.assertIn("PostgreSQL и Ansible", description)
        self.assertIn("Хвост описания", description)
        self.assertNotIn("не должно попасть", description)
        self.assertNotIn("Похожие вакансии", description)


class FetchRssTests(unittest.TestCase):
    def test_remote_rss_passes_area_and_schedule(self):
        client = HHClient(delay=0)
        captured = {}

        def fake_request(url, opener=None, timeout=30):
            captured["url"] = url
            return (
                "<?xml version='1.0'?><rss version='2.0'><channel></channel></rss>",
                url,
            )

        with patch("bot.hh._request", side_effect=fake_request):
            self.assertEqual(client.fetch_rss("DevOps", "113", remote=True), [])
        self.assertIn("area=113", captured["url"])
        self.assertIn("schedule=remote", captured["url"])

        with patch("bot.hh._request", side_effect=fake_request):
            client.fetch_rss("DevOps", "3")
        self.assertIn("area=3", captured["url"])
        self.assertNotIn("schedule=", captured["url"])


if __name__ == "__main__":
    unittest.main()
