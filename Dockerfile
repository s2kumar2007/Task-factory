# Sandbox image used to run untrusted patches and tests.
# Build:  docker build -t coding-task-factory-sandbox .
# The sandbox runs it with --network none --memory 512m as a non-root user.
FROM python:3.11-slim

RUN pip install --no-cache-dir "pytest>=8" \
 && useradd --create-home --uid 1000 runner

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONHASHSEED=0

USER runner
WORKDIR /work
