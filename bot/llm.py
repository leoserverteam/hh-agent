"""Генерация сопроводительных писем через OpenCode CLI (бесплатная DeepSeek).

OpenCode вызывается как отдельный процесс в режиме `--standalone --archived`
с агентом `letter-writer` (`.opencode/agents/letter-writer.md`), у которого
запрещены все инструменты: модель получает только текст промпта и возвращает
только текст письма. Авторизация не нужна — бесплатная модель OpenCode
доступна анонимно, но имеет лимит запросов.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

from .hh import Vacancy

log = logging.getLogger("hh-agent.llm")

PROJECT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CANDIDATE = PROJECT_DIR / "candidate.md"
DEFAULT_MODEL = "opencode/deepseek-v4.1-flash-free"
DEFAULT_AGENT = "letter-writer"
MAX_DESCRIPTION_CHARS = 6000
MAX_LETTER_CHARS = 2500


class LLMError(Exception):
    """Не удалось получить письмо от OpenCode."""


class LLMLimitError(LLMError):
    """Исчерпан бесплатный лимит модели OpenCode."""


def load_candidate(path: str | Path | None = None) -> str:
    candidate_path = Path(path) if path else DEFAULT_CANDIDATE
    try:
        return candidate_path.read_text(encoding="utf-8").strip()
    except OSError as error:
        raise LLMError(f"не читается профиль кандидата {candidate_path}: {error}") from error


def build_prompt(vacancy: Vacancy, candidate: str) -> str:
    description = (vacancy.description or "").strip()
    if len(description) > MAX_DESCRIPTION_CHARS:
        description = description[:MAX_DESCRIPTION_CHARS] + "\n…"

    parts = [
        "Напиши сопроводительное письмо для отклика на вакансию.",
        "",
        "<candidate>",
        candidate.strip(),
        "</candidate>",
        "",
        "<vacancy>",
        f"Название: {vacancy.title}",
    ]
    if vacancy.company:
        parts.append(f"Компания: {vacancy.company}")
    if vacancy.salary:
        parts.append(f"Зарплата: {vacancy.salary}")
    if vacancy.address or vacancy.region:
        parts.append(f"Локация: {vacancy.address or vacancy.region}")
    if vacancy.experience:
        parts.append(f"Опыт: {vacancy.experience}")
    if vacancy.formats:
        parts.append(f"Формат: {vacancy.formats}")
    parts.extend(
        [
            "Описание:",
            description or "(описание недоступно)",
            "</vacancy>",
        ]
    )
    return "\n".join(parts)


def _clean_letter(text: str) -> str:
    letter = text.strip()
    if letter.startswith("```"):
        lines = letter.splitlines()
        if len(lines) >= 2 and lines[-1].strip().startswith("```"):
            letter = "\n".join(lines[1:-1]).strip()
    if len(letter) > MAX_LETTER_CHARS:
        letter = letter[:MAX_LETTER_CHARS].rstrip() + "…"
    return letter


def parse_opencode_output(stdout: str, stderr: str = "", returncode: int = 0) -> str:
    """Разбирает JSONL-вывод `opencode run --format json`.

    Возвращает текст письма или бросает LLMLimitError / LLMError.
    """
    texts: list[str] = []
    errors: list[str] = []
    limit_hit = False

    for raw_line in (stdout or "").splitlines():
        line = raw_line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue

        kind = event.get("type")
        if kind == "text":
            text = (event.get("part") or {}).get("text")
            if isinstance(text, str) and text.strip():
                texts.append(text.strip())
        elif kind == "error":
            info = event.get("error") or {}
            message = str(info.get("message") or "")
            error_type = str(info.get("type") or "")
            status = info.get("status")
            if message:
                errors.append(message)
            lower = f"{error_type} {message}".lower()
            if (
                status == 429
                or "limit" in error_type.lower()
                or "usage limit" in lower
                or "free limit" in lower
                or "rate limit" in lower
            ):
                limit_hit = True

    letter = _clean_letter("\n".join(texts))
    if letter:
        return letter

    detail = errors[-1] if errors else ""
    if not detail:
        stderr_lines = [line.strip() for line in (stderr or "").splitlines() if line.strip()]
        detail = (
            stderr_lines[-1]
            if stderr_lines
            else f"opencode завершился с кодом {returncode}"
        )
    combined = f"{detail} {stderr or ''}".lower()
    if not limit_hit and any(
        token in combined
        for token in ("usage limit", "free limit", "rate limit", "too many requests")
    ):
        limit_hit = True
    if limit_hit:
        raise LLMLimitError(detail[:300] or "бесплатный лимит OpenCode исчерпан")
    raise LLMError(str(detail)[:300])


class LetterGenerator:
    def __init__(self, cfg: dict, candidate_path: str | None = None) -> None:
        llm_cfg = cfg.get("llm") if isinstance(cfg, dict) else None
        llm_cfg = llm_cfg if isinstance(llm_cfg, dict) else {}
        self.model = os.environ.get("OPENCODE_MODEL") or llm_cfg.get("model") or DEFAULT_MODEL
        fallback = llm_cfg.get("fallback_models") or []
        self.models = list(
            dict.fromkeys(
                model
                for model in [self.model, *fallback]
                if isinstance(model, str) and model.strip()
            )
        )
        self.agent = os.environ.get("OPENCODE_AGENT") or llm_cfg.get("agent") or DEFAULT_AGENT
        self.timeout = int(llm_cfg.get("timeout_sec", 120))
        self.binary = (
            os.environ.get("OPENCODE_BIN")
            or shutil.which("opencode")
            or "opencode"
        )
        self.candidate_path = candidate_path or os.environ.get("CANDIDATE_PATH")

    def _generate_with_model(self, model: str, prompt: str) -> str:
        cmd = [
            self.binary,
            "run",
            "--standalone",
            "--archived",
            "--agent",
            self.agent,
            "--model",
            model,
            "--format",
            "json",
            prompt,
        ]
        env = os.environ.copy()
        env.setdefault("HOME", "/home/app")
        env["NO_COLOR"] = "1"
        env.setdefault("OPENCODE_DISABLE_AUTOUPDATE", "1")

        try:
            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                start_new_session=True,
                env=env,
            )
        except OSError as error:
            raise LLMError(f"OpenCode CLI недоступен ({self.binary}): {error}") from error

        try:
            stdout, stderr = process.communicate(timeout=self.timeout)
        except subprocess.TimeoutExpired as error:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.communicate()
            raise LLMError(f"OpenCode не ответил за {self.timeout} с") from error

        return parse_opencode_output(stdout, stderr, process.returncode)

    def generate(self, vacancy: Vacancy) -> str:
        if not (vacancy.description or "").strip():
            raise LLMError("нет описания вакансии")
        prompt = build_prompt(vacancy, load_candidate(self.candidate_path))

        started = time.monotonic()
        limit_error: LLMLimitError | None = None
        last_error: LLMError | None = None
        for index, model in enumerate(self.models):
            try:
                letter = self._generate_with_model(model, prompt)
            except LLMLimitError as error:
                if limit_error is None:
                    limit_error = error
                log.warning("model %s: free limit reached", model)
                if index + 1 < len(self.models):
                    log.info("trying fallback model %s", self.models[index + 1])
                    continue
                break
            except LLMError as error:
                if index == 0:
                    raise
                # Запасная модель может быть недоступна/устареть — пробуем следующую.
                last_error = error
                log.warning("fallback model %s failed: %s", model, error)
                continue

            log.info(
                "letter generated in %.1fs (model=%s, chars=%d)",
                time.monotonic() - started,
                model,
                len(letter),
            )
            return letter

        if limit_error is not None:
            raise LLMLimitError(
                f"бесплатный лимит исчерпан (проверено моделей: {len(self.models)}): "
                f"{limit_error}"
            )
        raise last_error or LLMError("не удалось сгенерировать письмо")
