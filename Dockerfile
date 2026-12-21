# Стадия 1: скачиваем и проверяем OpenCode CLI, чтобы архив не попал в итоговый образ.
FROM python:3.12-slim AS opencode

# OpenCode CLI 2.4.5 (linux-x64) с официального GitHub-релиза.
ADD https://github.com/anomalyco/opencode/releases/download/v2.4.5/opencode-linux-x64.tar.gz /tmp/opencode.tar.gz
RUN echo "51a439e5522d4dd05c2ac8e97cf3cfddeffdc3d4116f644acb901741d940fdff  /tmp/opencode.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/opencode.tar.gz -C /tmp opencode \
    && chmod 755 /tmp/opencode


# Стадия 2: сам бот.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    OPENCODE_DISABLE_AUTOUPDATE=1

WORKDIR /app

COPY --from=opencode /tmp/opencode /usr/local/bin/opencode
COPY . .

# Тесты выполняются на этапе сборки: если фильтры/парсеры/письма сломаны, образ не соберётся.
RUN opencode --version \
    && python -m unittest discover -s tests -t . \
    && useradd --uid 10001 --create-home app \
    && mkdir -p /data && chown app:app /data

# OpenCode хранит сессии и кэш в $HOME/.local/share/opencode — он должен быть доступен на запись.
ENV HOME=/home/app
USER app
VOLUME ["/data"]

CMD ["python", "main.py"]
