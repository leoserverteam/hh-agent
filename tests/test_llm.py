import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bot.hh import Vacancy
from bot.llm import (
    LLMError,
    LLMLimitError,
    LetterGenerator,
    build_prompt,
    load_candidate,
    parse_opencode_output,
)

SUCCESS_STREAM = "\n".join(
    [
        json.dumps({"type": "step_start", "sessionID": "ses_1"}),
        "какой-то лог не в JSON",
        json.dumps(
            {
                "type": "text",
                "part": {"id": "prt_1", "text": "Здравствуйте! Готов письмо."},
            },
            ensure_ascii=False,
        ),
        json.dumps({"type": "step_finish", "part": {"reason": "stop"}}),
    ]
)

LIMIT_STREAM = json.dumps(
    {
        "type": "error",
        "error": {
            "type": "provider.free-limit",
            "message": "Free usage limit reached. Subscribe to OpenCode Go.",
            "status": 429,
        },
    }
)

OTHER_ERROR_STREAM = json.dumps(
    {
        "type": "error",
        "error": {"type": "provider.auth", "message": "Provider error 500"},
    }
)


def make_vacancy(**kwargs) -> Vacancy:
    defaults = dict(
        id="123",
        title="DevOps-инженер",
        url="https://hh.ru/vacancy/123",
        company="ООО Ромашка",
        salary="от 150 000 ₽",
        address="Екатеринбург, ул. Ленина",
        description="Linux, Docker, GitLab CI/CD, Nginx, PostgreSQL.",
        experience="1–3 года",
        formats="Удалённо",
    )
    defaults.update(kwargs)
    return Vacancy(**defaults)


class PromptTests(unittest.TestCase):
    def test_prompt_contains_candidate_and_vacancy_fields(self):
        prompt = build_prompt(make_vacancy(), load_candidate())
        self.assertIn("<candidate>", prompt)
        self.assertIn("СКБ Контур", prompt)
        self.assertIn("<vacancy>", prompt)
        self.assertIn("DevOps-инженер", prompt)
        self.assertIn("ООО Ромашка", prompt)
        self.assertIn("от 150 000 ₽", prompt)
        self.assertIn("Екатеринбург, ул. Ленина", prompt)
        self.assertIn("Linux, Docker, GitLab CI/CD", prompt)

    def test_long_description_is_truncated(self):
        prompt = build_prompt(make_vacancy(description="я" * 10000), "резюме")
        self.assertLess(len(prompt), 7000)
        self.assertIn("…", prompt)

    def test_candidate_file_exists_and_has_no_phone(self):
        candidate = load_candidate()
        self.assertIn("Леонид Семак", candidate)
        self.assertNotIn("+7 995", candidate)

    def test_missing_candidate_file_raises(self):
        with self.assertRaises(LLMError):
            load_candidate("/nonexistent/candidate.md")


class OutputParsingTests(unittest.TestCase):
    def test_success_stream(self):
        self.assertEqual(
            parse_opencode_output(SUCCESS_STREAM, returncode=0),
            "Здравствуйте! Готов письмо.",
        )

    def test_code_fence_is_removed(self):
        stream = json.dumps(
            {
                "type": "text",
                "part": {"text": "```\nГотовое письмо\n```"},
            },
            ensure_ascii=False,
        )
        self.assertEqual(parse_opencode_output(stream), "Готовое письмо")

    def test_free_limit_error(self):
        with self.assertRaises(LLMLimitError):
            parse_opencode_output(LIMIT_STREAM, returncode=1)

    def test_free_limit_from_stderr(self):
        with self.assertRaises(LLMLimitError):
            parse_opencode_output("", stderr="Error: Free usage limit reached\n", returncode=1)

    def test_other_error(self):
        with self.assertRaises(LLMError) as ctx:
            parse_opencode_output(OTHER_ERROR_STREAM, returncode=1)
        self.assertIn("Provider error 500", str(ctx.exception))

    def test_empty_output_uses_stderr(self):
        with self.assertRaises(LLMError) as ctx:
            parse_opencode_output("", stderr="fatal: boom\n", returncode=1)
        self.assertIn("fatal: boom", str(ctx.exception))

    def test_empty_output_without_stderr(self):
        with self.assertRaises(LLMError) as ctx:
            parse_opencode_output("", returncode=7)
        self.assertIn("кодом 7", str(ctx.exception))


class GeneratorInvocationTests(unittest.TestCase):
    def test_generate_calls_opencode_with_agent_and_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            argv_file = tmp_path / "argv.txt"
            fake_bin = tmp_path / "opencode"
            fake_bin.write_text(
                "#!/bin/sh\n"
                f'printf "%s\\n" "$@" > "{argv_file}"\n'
                "printf '%s\\n' '{\"type\":\"text\",\"part\":{\"text\":\"Письмо готово\"}}'\n",
                encoding="utf-8",
            )
            fake_bin.chmod(fake_bin.stat().st_mode | stat.S_IXUSR)

            cfg = {
                "llm": {
                    "model": "opencode/deepseek-v4.1-flash-free",
                    "agent": "letter-writer",
                    "timeout_sec": 30,
                }
            }
            with patch.dict(os.environ, {"OPENCODE_BIN": str(fake_bin)}):
                generator = LetterGenerator(cfg)
                letter = generator.generate(make_vacancy())

            self.assertEqual(letter, "Письмо готово")
            argv = argv_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual(argv[0], "run")
            self.assertIn("--standalone", argv)
            self.assertIn("--archived", argv)
            self.assertEqual(argv[argv.index("--agent") + 1], "letter-writer")
            self.assertEqual(
                argv[argv.index("--model") + 1], "opencode/deepseek-v4.1-flash-free"
            )
            self.assertEqual(argv[argv.index("--format") + 1], "json")
            self.assertIn(
                build_prompt(make_vacancy(), load_candidate()),
                argv_file.read_text(encoding="utf-8"),
            )

    def test_empty_description_does_not_call_opencode(self):
        generator = LetterGenerator({})
        with self.assertRaises(LLMError):
            generator.generate(make_vacancy(description=""))

    def test_missing_binary_raises_llm_error(self):
        cfg = {"llm": {"timeout_sec": 5}}
        with patch.dict(os.environ, {"OPENCODE_BIN": "/nonexistent/opencode"}):
            generator = LetterGenerator(cfg)
        with self.assertRaises(LLMError):
            generator.generate(make_vacancy())

    def _fake_bin(self, tmp_path: Path, models_file: Path, limit_models: str) -> Path:
        fake_bin = tmp_path / "opencode"
        fake_bin.write_text(
            "#!/bin/sh\n"
            'model=""\n'
            'prev=""\n'
            'for arg in "$@"; do\n'
            '  if [ "$prev" = "--model" ]; then model="$arg"; fi\n'
            '  prev="$arg"\n'
            "done\n"
            f'printf "%s\\n" "$model" >> "{models_file}"\n'
            f'case "$model" in {limit_models})\n'
            "  printf '%s\\n' "
            "'{\"type\":\"error\",\"error\":{\"type\":\"provider.free-limit\","
            "\"message\":\"Free usage limit reached\",\"status\":429}}'\n"
            "  exit 1\n"
            "  ;;\n"
            "esac\n"
            "printf '%s\\n' "
            "'{\"type\":\"text\",\"part\":{\"text\":\"Письмо готово\"}}'\n",
            encoding="utf-8",
        )
        fake_bin.chmod(fake_bin.stat().st_mode | stat.S_IXUSR)
        return fake_bin

    def test_falls_back_to_next_free_model_on_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            models_file = tmp_path / "models.txt"
            fake_bin = self._fake_bin(
                tmp_path, models_file, "opencode/deepseek-v4.1-flash-free"
            )
            cfg = {
                "llm": {
                    "model": "opencode/deepseek-v4.1-flash-free",
                    "fallback_models": [
                        "opencode/deepseek-v4.1-flash-free",
                        "opencode/big-pickle",
                        "opencode/mimo-v2.6-flash-free",
                    ],
                    "timeout_sec": 30,
                }
            }
            with patch.dict(os.environ, {"OPENCODE_BIN": str(fake_bin)}):
                generator = LetterGenerator(cfg)
                letter = generator.generate(make_vacancy())
            self.assertEqual(letter, "Письмо готово")
            self.assertEqual(generator.models[0], "opencode/deepseek-v4.1-flash-free")
            self.assertEqual(generator.models[1], "opencode/big-pickle")
            self.assertEqual(
                models_file.read_text(encoding="utf-8").splitlines(),
                ["opencode/deepseek-v4.1-flash-free", "opencode/big-pickle"],
            )

    def test_all_free_models_limit_raises_limit_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            models_file = tmp_path / "models.txt"
            fake_bin = self._fake_bin(tmp_path, models_file, "*")
            cfg = {
                "llm": {
                    "model": "opencode/deepseek-v4.1-flash-free",
                    "fallback_models": ["opencode/big-pickle"],
                    "timeout_sec": 30,
                }
            }
            with patch.dict(os.environ, {"OPENCODE_BIN": str(fake_bin)}):
                generator = LetterGenerator(cfg)
                with self.assertRaises(LLMLimitError):
                    generator.generate(make_vacancy())
            self.assertEqual(
                models_file.read_text(encoding="utf-8").splitlines(),
                ["opencode/deepseek-v4.1-flash-free", "opencode/big-pickle"],
            )

    def test_limit_error_wins_over_country_error_from_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_bin = tmp_path / "opencode"
            fake_bin.write_text(
                "#!/bin/sh\n"
                'model=""\n'
                'prev=""\n'
                'for arg in "$@"; do\n'
                '  if [ "$prev" = "--model" ]; then model="$arg"; fi\n'
                '  prev="$arg"\n'
                "done\n"
                'case "$model" in\n'
                "  opencode/deepseek-v4.1-flash-free)\n"
                "    printf '%s\\n' "
                "'{\"type\":\"error\",\"error\":{\"type\":\"provider.free-limit\","
                "\"message\":\"Free usage limit reached\",\"status\":429}}'\n"
                "    exit 1\n"
                "    ;;\n"
                "esac\n"
                "printf '%s\\n' "
                "'{\"type\":\"error\",\"error\":{\"type\":\"provider.geo\","
                "\"message\":\"This model is not available in your country\"}}'\n"
                "exit 1\n",
                encoding="utf-8",
            )
            fake_bin.chmod(fake_bin.stat().st_mode | stat.S_IXUSR)
            cfg = {
                "llm": {
                    "model": "opencode/deepseek-v4.1-flash-free",
                    "fallback_models": ["opencode/subq-savant-1.4-free"],
                    "timeout_sec": 30,
                }
            }
            with patch.dict(os.environ, {"OPENCODE_BIN": str(fake_bin)}):
                generator = LetterGenerator(cfg)
                with self.assertRaises(LLMLimitError) as ctx:
                    generator.generate(make_vacancy())
            self.assertNotIn("not available in your country", str(ctx.exception))

    def test_primary_non_limit_error_is_not_retried(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            models_file = tmp_path / "models.txt"
            fake_bin = tmp_path / "opencode"
            fake_bin.write_text(
                "#!/bin/sh\n"
                f'printf "call\\n" >> "{models_file}"\n'
                "printf '%s\\n' "
                "'{\"type\":\"error\",\"error\":{\"type\":\"provider.auth\","
                "\"message\":\"Provider error 500\"}}'\n",
                encoding="utf-8",
            )
            fake_bin.chmod(fake_bin.stat().st_mode | stat.S_IXUSR)
            cfg = {
                "llm": {
                    "model": "opencode/deepseek-v4.1-flash-free",
                    "fallback_models": ["opencode/big-pickle"],
                    "timeout_sec": 30,
                }
            }
            with patch.dict(os.environ, {"OPENCODE_BIN": str(fake_bin)}):
                generator = LetterGenerator(cfg)
                with self.assertRaises(LLMError) as ctx:
                    generator.generate(make_vacancy())
            self.assertNotIsInstance(ctx.exception, LLMLimitError)
            self.assertEqual(len(models_file.read_text(encoding="utf-8").splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
