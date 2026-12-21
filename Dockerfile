FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY . .

# Тесты выполняются на этапе сборки: если фильтры/парсеры сломаны, образ не соберётся.
RUN python -m unittest discover -s tests -t . \
    && useradd --uid 10001 --create-home app \
    && mkdir -p /data && chown app:app /data

USER app
VOLUME ["/data"]

CMD ["python", "main.py"]
