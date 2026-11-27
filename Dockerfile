FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    git ca-certificates build-essential libbz2-dev zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*

# mac_apt in its own virtual environment, at a pinned release.
ARG MACAPT_VERSION=v.1.39.0
RUN git clone --depth 1 --branch ${MACAPT_VERSION} https://github.com/ydkhatri/mac_apt.git /mac_apt \
    && python -m venv /mac_apt/.venv \
    && cd /mac_apt && /mac_apt/.venv/bin/pip install --no-cache-dir -r requirements.txt
ENV MACAPT_DIR=/mac_apt
ENV MACAPT_PYTHON=/mac_apt/.venv/bin/python
ENV MACAPT_VERSION=${MACAPT_VERSION}

WORKDIR /openrelik
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/
COPY uv.lock pyproject.toml .python-version ./
RUN uv sync --locked --no-install-project --no-dev
COPY . ./
RUN uv sync --locked --no-dev
ENV PATH="/openrelik/.venv/bin:$PATH"

CMD ["celery", "--app=src.app", "worker", "--task-events", "--concurrency=1", "--loglevel=INFO"]
