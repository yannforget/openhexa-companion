# Stage 1: build the React frontend.
FROM node:22-slim AS frontend

WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend ./
RUN npm run build

# Stage 2: the companion server (MCP + OAuth + GraphQL proxy + API + SPA).
FROM ghcr.io/astral-sh/uv:0.13-python3.13-trixie-slim

ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_NO_DEV=1
WORKDIR /app

# Dependencies first, so code changes don't reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --extra server --no-install-project
COPY LICENSE README.md ./
COPY src ./src
COPY --from=frontend /frontend/dist ./src/openhexa/companion/server/static/app
RUN uv sync --locked --extra server

EXPOSE 8000
CMD ["/app/.venv/bin/python", "-m", "openhexa.companion.server", "--host", "0.0.0.0", "--port", "8000"]
