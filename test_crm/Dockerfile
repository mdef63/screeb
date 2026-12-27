# Отдельный контейнер тестовой CRM «Приёмника ссылок».
# Только стандартная библиотека Python, без pip-зависимостей.
#
# Сборка и запуск (из папки test_crm):
#   docker compose up -d --build
# Или напрямую:
#   docker build -t screeb-test-crm .
#   docker run -d --name screeb-test-crm -p 127.0.0.1:8765:8765 screeb-test-crm

FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY server.py page.html ./

EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/state', timeout=2).read()" || exit 1

# Внутри контейнера слушаем 0.0.0.0, но наружу порт публикуется только на
# 127.0.0.1 (см. docker-compose.yml / -p 127.0.0.1:8765:8765).
CMD ["python", "server.py", "--host", "0.0.0.0", "--port", "8765"]
