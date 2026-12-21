"""HTTP-клиент и парсеры hh.ru (RSS поиска + страница вакансии).

Официальный API hh.ru для соискателей закрыт с 15.12.2025, поэтому
используется публичный RSS поиска и HTML страницы вакансии.
Только stdlib, чтобы образ собирался без pip-зависимостей.
"""

from __future__ import annotations

import html
import http.cookiejar
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from html.parser import HTMLParser

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}


@dataclass
class Vacancy:
    id: str
    title: str
    url: str
    company: str = ""
    region: str = ""
    salary: str = ""
    created: str = ""
    pub_date: str = ""
    query: str = ""
    # заполняется после загрузки страницы вакансии
    description: str = ""
    address: str = ""
    experience: str = ""
    formats: str = ""


def _clean(fragment: str) -> str:
    text = re.sub(r"<[^>]+>", " ", fragment)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _normalize_salary(value: str) -> str:
    value = (value or "").strip()
    if value.lower() in {"не указан", "не указана", ""}:
        return ""
    return value


def parse_rss(xml_text: str) -> list[Vacancy]:
    """Разбирает RSS-ленту поиска hh.ru в список Vacancy."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    result: list[Vacancy] = []
    for item in root.iter("item"):
        link = (item.findtext("link") or "").strip()
        match = re.search(r"/vacancy/(\d+)", link)
        if not match:
            continue

        description = item.findtext("description") or ""
        fields = {
            key.strip(): _clean(value)
            for key, value in re.findall(r"<p>\s*([^:<]+):\s*(.*?)</p>", description, re.S)
        }
        vacancy_id = match.group(1)
        result.append(
            Vacancy(
                id=vacancy_id,
                title=_clean(item.findtext("title") or ""),
                url=f"https://hh.ru/vacancy/{vacancy_id}",
                company=fields.get("Вакансия компании", ""),
                region=fields.get("Регион", ""),
                salary=_normalize_salary(fields.get("Предполагаемый уровень месячного дохода", "")),
                created=fields.get("Создана", ""),
                pub_date=(item.findtext("pubDate") or "").strip(),
            )
        )
    return result


class _ElementTextExtractor(HTMLParser):
    """Собирает текст элемента с заданным data-qa с учётом вложенности."""

    def __init__(self, data_qa: str) -> None:
        super().__init__(convert_charrefs=True)
        self.data_qa = data_qa
        self.depth = 0
        self.active = False
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        if not self.active:
            if dict(attrs).get("data-qa") == self.data_qa:
                self.active = True
                self.depth = 1
            return
        if tag in VOID_TAGS:
            if tag in {"br", "hr"}:
                self.parts.append("\n")
            return
        self.depth += 1
        if tag in {"p", "li", "div", "h1", "h2", "h3", "tr"}:
            self.parts.append("\n")

    def handle_startendtag(self, tag: str, attrs) -> None:
        if self.active and tag in {"br", "hr"}:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if not self.active or tag in VOID_TAGS:
            return
        self.depth -= 1
        if self.depth <= 0:
            self.active = False

    def handle_data(self, data: str) -> None:
        if self.active:
            self.parts.append(data)

    def text(self) -> str:
        value = "".join(self.parts)
        value = re.sub(r"[ \t\xa0]+", " ", value)
        value = re.sub(r"\n\s*\n+", "\n", value)
        return value.strip()


def _extract(page_html: str, data_qa: str) -> str:
    parser = _ElementTextExtractor(data_qa)
    parser.feed(page_html)
    parser.close()
    return parser.text()


def parse_vacancy_page(page_html: str) -> dict[str, str]:
    """Вытаскивает описание и условия из HTML страницы вакансии."""
    work_formats = _extract(page_html, "work-formats-text")
    hiring_formats = _extract(page_html, "vacancy-hiring-formats")
    formats = "\n".join(part for part in (work_formats, hiring_formats) if part)
    return {
        "title": _extract(page_html, "vacancy-title"),
        "company": _extract(page_html, "vacancy-company-name"),
        "salary": _normalize_salary(_extract(page_html, "vacancy-salary")),
        "experience": _extract(page_html, "vacancy-experience"),
        "formats": formats,
        "address": _extract(page_html, "vacancy-view-raw-address"),
        "description": _extract(page_html, "vacancy-description"),
    }


def _request(url: str, opener=None, timeout: int = 30) -> tuple[str, str]:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept-Language": "ru-RU,ru;q=0.9",
        },
    )
    if opener is not None:
        with opener.open(request, timeout=timeout) as response:
            return response.read().decode("utf-8", "replace"), response.geturl()
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", "replace"), response.geturl()


class HHClient:
    def __init__(self, delay: float = 1.0) -> None:
        cookie_jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(cookie_jar)
        )
        self.delay = delay
        self._last_request = 0.0

    def _throttle(self) -> None:
        wait = self.delay - (time.monotonic() - self._last_request)
        if wait > 0:
            time.sleep(wait)
        self._last_request = time.monotonic()

    def fetch_rss(
        self,
        query: str,
        area: str = "3",
        remote: bool = False,
        schedule: str = "remote",
    ) -> list[Vacancy]:
        params = {"text": query, "area": area, "order_by": "publication_time"}
        if remote:
            # hh.ru RSS принимает legacy-параметр schedule=remote (аналог work_format=REMOTE).
            params["schedule"] = schedule
        self._throttle()
        body, _ = _request(
            f"https://hh.ru/search/vacancy/rss?{urllib.parse.urlencode(params)}",
            opener=self.opener,
        )
        vacancies = parse_rss(body)
        for vacancy in vacancies:
            vacancy.query = query
        return vacancies

    def fetch_details(self, vacancy: Vacancy) -> None:
        """Догружает описание вакансии. Ошибки не критичны — карточка всё равно уйдёт."""
        self._throttle()
        try:
            page, _ = _request(
                f"https://hh.ru/vacancy/{vacancy.id}", opener=self.opener
            )
        except Exception:
            return
        details = parse_vacancy_page(page)
        vacancy.description = details["description"]
        vacancy.address = details["address"]
        vacancy.experience = details["experience"]
        vacancy.formats = details["formats"]
        if not vacancy.company:
            vacancy.company = details["company"]
        if not vacancy.salary:
            vacancy.salary = details["salary"]
        if not vacancy.title:
            vacancy.title = details["title"]
