FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.11.29 /uv /uvx /bin/
WORKDIR /srv/twiggy
ENV UV_PYTHON_DOWNLOADS=never PYTHONUNBUFFERED=1
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --locked --no-dev
COPY app app
COPY scripts scripts
COPY migrations migrations
COPY alembic.ini ./
RUN useradd --create-home --uid 10001 twiggy && mkdir data && chown twiggy:twiggy data
USER twiggy
ENV PATH="/srv/twiggy/.venv/bin:$PATH"
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
