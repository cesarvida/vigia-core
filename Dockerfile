# Imagen con los programas de Vigía: la ingesta en directo y los informes de calidad (ver
# docker-compose.yml).

# 1. Instalar las dependencias exactas de uv.lock, sin las de desarrollo.
FROM ghcr.io/astral-sh/uv:0.13.13-python3.12-trixie-slim AS instalacion
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_NO_DEV=1 UV_PYTHON_DOWNLOADS=0
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-install-project
COPY . .
RUN uv sync --locked

# 2. La imagen final: solo Python y la aplicación, con un usuario sin permisos de administrador.
FROM python:3.12-slim-trixie
RUN useradd --system --uid 999 vigia
COPY --from=instalacion /app /app
WORKDIR /app
USER vigia
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
CMD ["python", "scripts/ingesta.py"]
