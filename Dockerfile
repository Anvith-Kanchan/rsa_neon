FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    passwd \
    curl \
    && rm -rf /var/lib/apt/lists/*

ARG REQUIREMENTS_FILE=requirements.txt
COPY requirements*.txt /app/
RUN pip install --upgrade pip && pip install -r "/app/${REQUIREMENTS_FILE}"

RUN useradd --create-home --uid 10001 appuser
RUN mkdir -p /home/appuser/.cache/huggingface \
    && chown -R appuser:appuser /home/appuser/.cache
COPY --chown=appuser:appuser . /app
USER appuser
ENV HF_HOME=/home/appuser/.cache/huggingface

EXPOSE 8000

CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "2", "--worker-class", "gthread", "--threads", "16", "--timeout", "120", "--graceful-timeout", "30", "--keep-alive", "5", "--max-requests", "2000", "--max-requests-jitter", "200", "--limit-request-line", "4094", "--limit-request-fields", "100", "--limit-request-field_size", "8190", "--access-logfile", "-", "--error-logfile", "-", "--capture-output", "app.wsgi:app"]
