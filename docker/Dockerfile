# StreamDrop Miner for Docker: the same Python backend as the Windows app, a web
# interface on port 8080, and a real Chrome on a virtual screen (Kick blocks
# headless Chrome). Build from the repository root:
#   docker build -f docker/Dockerfile -t streamdropminer .
FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    KDM_DATA_DIR=/data \
    HOME=/data/home \
    DISPLAY=:99 \
    KDM_WEB_PORT=8080

# Google Chrome (amd64 only: Google publishes no arm64 Linux build), a virtual
# screen and a VNC server. Chrome brings its own libraries; nothing else is
# installed, to keep the image small.
ARG NOVNC_VERSION=1.5.0
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates xvfb x11vnc tini fonts-liberation \
 && python -c "import urllib.request; urllib.request.urlretrieve('https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb', '/tmp/chrome.deb')" \
 && apt-get install -y --no-install-recommends /tmp/chrome.deb \
 && find /opt/google/chrome/locales -type f ! -name 'en-US.pak' -delete \
 && rm -rf /tmp/chrome.deb /var/lib/apt/lists/* /var/cache/apt/* /usr/share/doc/* /usr/share/man/*

# The browser viewer for signing in: noVNC's web files and websockify from pip
# (the Debian packages would add a second Python).
RUN pip install --no-cache-dir --no-deps websockify \
 && python -c "import io, tarfile, urllib.request; data = urllib.request.urlopen('https://github.com/novnc/noVNC/archive/refs/tags/v${NOVNC_VERSION}.tar.gz').read(); tarfile.open(fileobj=io.BytesIO(data)).extractall('/opt')" \
 && mv /opt/noVNC-${NOVNC_VERSION} /opt/novnc \
 && rm -rf /opt/novnc/tests /opt/novnc/docs /opt/novnc/snap /opt/novnc/utils \
 && ln -sf vnc.html /opt/novnc/index.html

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
 && pip install --no-cache-dir pywebpush

COPY core ./core
COPY utils ./utils
COPY docker ./docker
COPY docs/release-notes ./docs/release-notes
COPY LICENSE ./LICENSE

# Shown in the web interface; the workflow passes the app version.
ARG KDM_VERSION=dev
ENV KDM_VERSION=${KDM_VERSION}
RUN chmod +x docker/entrypoint.sh

VOLUME /data
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s \
  CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('KDM_WEB_PORT', '8080'), timeout=4)"

ENTRYPOINT ["tini", "--", "/app/docker/entrypoint.sh"]
