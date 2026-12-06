# Repository pallets/click at commit c06d2d0a6aee6bcc50bd8257be2a4a592f4e75d0 (unmodified), with its own test dependencies.
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
RUN git init -q . \
 && git remote add origin https://github.com/pallets/click \
 && git fetch -q --depth 1 origin c06d2d0a6aee6bcc50bd8257be2a4a592f4e75d0 \
 && git checkout -q FETCH_HEAD \
 && test "$(git rev-parse HEAD)" = "c06d2d0a6aee6bcc50bd8257be2a4a592f4e75d0"
RUN pip install --no-cache-dir -e . "pytest==9.0.2"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0
