"""Конфигурация бота: config.json + переопределения из переменных окружения."""

from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "config.json"


def load_config(path: str | None = None) -> dict:
    config_path = path or os.environ.get("CONFIG_PATH") or str(DEFAULT_CONFIG)
    with open(config_path, encoding="utf-8") as file:
        cfg = json.load(file)

    env = os.environ
    if env.get("CHECK_INTERVAL_SEC"):
        cfg["check_interval_sec"] = int(env["CHECK_INTERVAL_SEC"])
    if env.get("HH_AREA"):
        cfg["area"] = env["HH_AREA"]
    return cfg
