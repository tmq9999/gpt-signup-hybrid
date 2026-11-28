# syntax=docker/dockerfile:1
#
# gpt_signup_hybrid — Docker Desktop multi-stage image (Linux amd64/arm64).
# Includes:
#   - Python 3.13 + curl_cffi (Chrome TLS impersonation) + FastAPI/Uvicorn
#   - Node.js runtime (for in-container OpenAI Sentinel Turnstile/SO VM execution)
#   - Playwright Chromium (warm browser pool for Stripe passive verification & fallback)
#   - Playwright Firefox + Camoufox + Xvfb (anti-detect browser phase)
#   - Tini PID 1 init + SQLite auto-migration entrypoint + healthcheck

# ===========================================================================
# Stage 1: builder — Python venv + pre-baked Chromium, Firefox & Camoufox
# ===========================================================================
FROM python:3.13-slim-bookworm AS builder

ENV HOME=/home/appuser \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PLAYWRIGHT_BROWSERS_PATH=/home/appuser/.cache/ms-playwright

RUN useradd -m -u 10001 appuser

RUN apt-get update && apt-get install -y --no-install-recommends \
      build-essential \
      ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY requirements.txt .

RUN python -m venv /opt/venv \
    && . /opt/venv/bin/activate \
    && pip install --upgrade pip \
    && grep -ivE '^(#|[[:space:]]*$|pyobjc-core|pyobjc-framework-Cocoa)' requirements.txt > requirements.linux.txt \
    && pip install -r requirements.linux.txt

ENV PATH=/opt/venv/bin:$PATH

COPY MultiloginSDK /tmp/MultiloginSDK
RUN pip install /tmp/MultiloginSDK && rm -rf /tmp/MultiloginSDK

# Pre-bake Playwright Chromium, Playwright Firefox, and Camoufox binary into $HOME/.cache.
RUN playwright install chromium firefox \
    && python -m camoufox fetch \
    && chown -R appuser:appuser /home/appuser/.cache

# ===========================================================================
# Stage 2: runtime — slim Bookworm + Xvfb + Node.js + browser shared libs
# ===========================================================================
FROM python:3.13-slim-bookworm AS runtime

ENV HOME=/home/appuser \
    PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PATH=/opt/venv/bin:$PATH \
    PLAYWRIGHT_BROWSERS_PATH=/home/appuser/.cache/ms-playwright \
    RUNTIME_DIR=/app/gpt_signup_hybrid/runtime

RUN useradd -m -u 10001 appuser

# Install Xvfb + xauth (virtual display), tini (PID 1 reaper), curl (healthcheck),
# and nodejs (executes OpenAI Sentinel sdk.js VM on Linux where Win64 DLL is absent).
RUN apt-get update && apt-get install -y --no-install-recommends \
      xvfb \
      xauth \
      curl \
      tini \
      nodejs \
      ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /opt/venv /opt/venv

# Shared OS libraries required by Chromium and Firefox/Camoufox
RUN playwright install-deps chromium firefox \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder --chown=appuser:appuser /home/appuser/.cache /home/appuser/.cache

COPY --chown=appuser:appuser . /app/gpt_signup_hybrid/
COPY --chown=appuser:appuser docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
# Strip potential Windows CRLF line endings so /bin/sh runs cleanly on Docker Desktop
RUN sed -i 's/\r$//' /usr/local/bin/docker-entrypoint.sh \
    && chmod +x /usr/local/bin/docker-entrypoint.sh \
    && mkdir -p /app/gpt_signup_hybrid/runtime/upi_qr \
                /app/gpt_signup_hybrid/runtime/sessions \
                /app/gpt_signup_hybrid/runtime/cache/stripe_bundles \
                /app/gpt_signup_hybrid/runtime/outlook_state \
                /app/gpt_signup_hybrid/runtime/outlook_pool \
    && chown -R appuser:appuser /app/gpt_signup_hybrid/runtime

WORKDIR /app/gpt_signup_hybrid
USER appuser

EXPOSE 8083 1455

HEALTHCHECK --interval=30s --timeout=10s --start-period=35s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8083/ >/dev/null || exit 1

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/docker-entrypoint.sh"]
CMD ["xvfb-run", "-a", "python", "-m", "gpt_signup_hybrid", "web", "--host", "0.0.0.0", "--port", "8083", "--unsafe-expose-network"]
