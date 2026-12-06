# colinhacks/zod at commit e8e206fa33ac5fe7ce20a2beb12d57b1cb3df653 (unmodified): pnpm install && pnpm build, tests with vitest.
FROM node:22-bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates python3 \
 && rm -rf /var/lib/apt/lists/*
RUN npm install -g pnpm@10.12.1
ENV CI=1
WORKDIR /app
RUN git init -q . \
 && git remote add origin https://github.com/colinhacks/zod.git \
 && git fetch -q --depth 1 origin e8e206fa33ac5fe7ce20a2beb12d57b1cb3df653 \
 && git checkout -q FETCH_HEAD \
 && test "$(git rev-parse HEAD)" = "e8e206fa33ac5fe7ce20a2beb12d57b1cb3df653"
RUN pnpm install --frozen-lockfile
RUN pnpm build
