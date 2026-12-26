FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.7 \
    /uv /usr/local/bin/uv

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/src \
    PATH="/app/.venv/bin:$PATH" \
    UV_PYTHON_DOWNLOADS=never

COPY pyproject.toml uv.lock ./

RUN uv sync --frozen --no-install-project

COPY . .

RUN useradd -m devpilot \
    && mkdir -p /state /app/data/memory \
    && chown devpilot:devpilot /state /app/data/memory

USER devpilot

EXPOSE 8000

ENTRYPOINT ["sh", "/app/entrypoint.sh"]

CMD ["uvicorn", "devpilot.main:create_app", \
     "--factory", "--host", "0.0.0.0", "--port", "8000", \
     "--no-access-log"]
