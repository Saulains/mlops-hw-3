# python:3.11.11-slim — multi-arch (linux/amd64, linux/arm64), совместим с Apple Silicon.
FROM python:3.11.11-slim-bookworm

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY nimbusdesk ./nimbusdesk
COPY conf ./conf
COPY tests ./tests
COPY tools ./tools
COPY data ./data
COPY docker/postgres/init ./docker/postgres/init

EXPOSE 8000

# По умолчанию — основное приложение; в compose для NimbusDesk задаётся другой CMD.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
