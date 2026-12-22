FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PORT=8000

WORKDIR /app

RUN useradd --create-home --uid 10001 appuser

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

# instance/ holds the default SQLite database, so the app user must own it.
RUN mkdir -p instance && chown appuser:appuser instance

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ['PORT'], timeout=4)"

# Bind, workers, threads and timeout come from gunicorn.conf.py. Access logging
# stays off because study set URLs are private links.
CMD ["sh", "-c", "flask --app app db upgrade && exec gunicorn app:app"]
