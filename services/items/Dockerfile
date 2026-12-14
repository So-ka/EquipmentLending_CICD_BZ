# syntax=docker/dockerfile:1
#
# Items service image: equipment API + availability projection consumer.
# Build context is the repository root:
#   docker build -f services/items/Dockerfile -t equipment-lending-items .
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Only the shared technical package and this service's code are copied.
COPY services/__init__.py ./services/
COPY services/common ./services/common
COPY services/items ./services/items

RUN useradd --system --uid 10001 --no-create-home app
USER app
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=6 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).status == 200 else 1)"
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "2", "--access-logfile", "-", "services.items.wsgi:app"]
