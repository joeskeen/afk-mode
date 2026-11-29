# Python 3.11+ bridge, optimised for CPU TTS/STT and async I/O.
FROM python:3.11-slim

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# System packages for audio + varlock CLI
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg \
        libopus0 \
        libopus-dev \
        libsndfile1 \
        curl \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Install varlock standalone binary for env validation + redaction.
# https://varlock.dev/getting-started/installation/
RUN curl -sSfL https://varlock.dev/install.sh | sh -s -- \
    && install -m 0755 /root/.config/varlock/bin/varlock /usr/local/bin/varlock \
    && varlock --version

WORKDIR /app

# Install the bridge Python package (editable for dev iteration)
COPY pyproject.toml ./
COPY src/ ./src/
COPY scripts/ ./scripts/
RUN pip install --upgrade pip \
    && pip install -e ".[dev]" \
    && python -c "import piper, mcp, faster_whisper; print('piper,mcp,faster_whisper ok')"

# Varlock env schema. .env itself is bind-mounted at /app/.env at run time
# so the user's secrets don't get baked into the image.
COPY .env.schema ./.env.schema
RUN mkdir -p /shared_audio /var/lib/bridge

# Default: run via `varlock run --` so env is validated, redacted on stdout,
# and injected at process start. docker-compose.yml may override.
CMD ["varlock", "run", "--", "python", "-m", "afk_mode_bridge"]
