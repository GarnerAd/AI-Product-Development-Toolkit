# syntax=docker/dockerfile:1

# ---- build stage: compile wheels so the runtime image needs no toolchain ----
FROM python:3.11-slim AS build
WORKDIR /build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
COPY requirements.txt .
RUN pip wheel --wheel-dir /wheels -r requirements.txt

# ---- runtime stage ----
FROM python:3.11-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

RUN useradd --create-home --uid 10001 neza

COPY --from=build /wheels /wheels
COPY requirements.txt .
RUN pip install --no-index --find-links=/wheels -r requirements.txt \
    && rm -rf /wheels

COPY app ./app
COPY pytest.ini* ./

# SQLite database and kill-switch flag live here; mount a volume over it.
RUN mkdir -p /app/data && chown -R neza:neza /app/data
ENV DATABASE_URL=sqlite:////app/data/neza.db \
    NEZA_KILL_FILE=/app/data/kill.flag \
    NEZA_CACHE_DIR=/app/data \
    API_HOST=0.0.0.0 \
    API_PORT=8000

USER neza
EXPOSE 8000
VOLUME ["/app/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/docs', timeout=4).status == 200 else 1)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
