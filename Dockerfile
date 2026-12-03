# The image for a Hugging Face Docker Space. README.md tells how to deploy it.
FROM python:3.12-slim-bookworm

COPY --from=ghcr.io/astral-sh/uv:0.12.8 /uv /bin/uv

# insightface installs the full opencv-python, which needs libGL and GLib.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# Hugging Face runs the container as user ID 1000.
RUN useradd -m -u 1000 user
USER user
ENV HOME=/home/user \
    PATH=/home/user/app/.venv/bin:$PATH \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /home/user/app

# Docker caches the dependencies apart from the code, so a code change does not install them again.
COPY --chown=user pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev
COPY --chown=user . .

# Download the InsightFace buffalo_l models (approximately 280 MB) into the image at build time.
RUN python -c "from scrapeland_yard import faces; faces._model()"

EXPOSE 7860
CMD ["uvicorn", "scrapeland_yard.app:app", "--host", "0.0.0.0", "--port", "7860"]
