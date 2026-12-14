# syntax=docker/dockerfile:1
#
# Test runner image (pytest against a separate test database).
# Build context is the repository root:
#   docker build -f tests/Dockerfile -t equipment-lending-tests .
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1
WORKDIR /srv
COPY requirements.txt requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt

COPY services ./services
COPY tests ./tests
COPY gateway ./gateway
COPY lending.py pytest.ini ./

CMD ["python", "-m", "pytest"]
