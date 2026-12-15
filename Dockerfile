# Flask/Gunicorn image for the WAAM research tool.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# Tesseract + poppler are needed for OCR of scanned PDFs on Linux.
RUN apt-get update && apt-get install -y --no-install-recommends \
        tesseract-ocr \
        poppler-utils \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Similar passages / Cause web use a separate fastembed worker. Keeping it in
# its own venv mirrors the local layout expected by defecttool/*.py.
RUN python -m venv /app/.venv-embed \
    && /app/.venv-embed/bin/pip install --no-cache-dir fastembed

COPY . .

RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin app \
    && mkdir -p /app/data \
    && chown -R app:app /app

USER app

EXPOSE 5050

CMD ["gunicorn", "--config", "gunicorn.conf.py", "wsgi:application"]
