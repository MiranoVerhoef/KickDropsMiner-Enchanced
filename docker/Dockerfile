# Kick Drop Miner for Docker: the same Python backend as the Windows app, a web
# interface on port 8080, and a real Chrome on a virtual screen (Kick blocks
# headless Chrome). Build from the repository root:
#   docker build -f docker/Dockerfile -t kickdropsminer .
FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    KDM_DATA_DIR=/data \
    HOME=/data/home \
    DISPLAY=:99 \
    KDM_WEB_PORT=8080

# Google Chrome (amd64 only: Google publishes no arm64 Linux build), a virtual
# screen, and a browser viewer (noVNC) for signing in to Kick.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      wget ca-certificates xvfb x11vnc novnc websockify tini \
      fonts-liberation fonts-noto-color-emoji \
 && wget -q -O /tmp/chrome.deb https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb \
 && apt-get install -y --no-install-recommends /tmp/chrome.deb \
 && rm -f /tmp/chrome.deb \
 && ln -sf vnc.html /usr/share/novnc/index.html \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY core ./core
COPY utils ./utils
COPY docker ./docker
RUN chmod +x docker/entrypoint.sh

VOLUME /data
EXPOSE 8080 6080
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s \
  CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('KDM_WEB_PORT', '8080'), timeout=4)"

ENTRYPOINT ["tini", "--", "/app/docker/entrypoint.sh"]
