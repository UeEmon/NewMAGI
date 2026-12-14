# ---- CesiumJS（npm 公開の配布物から Build/Cesium だけ取り出す）----
FROM python:3.12-slim AS cesium
ARG CESIUM_VERSION=1.148.1
ARG CESIUM_SHA256=296007749d5e2bc6797636d01aa37069dead33e1426bb945ddfbb411eab9c5c0
RUN python -c "import urllib.request; urllib.request.urlretrieve('https://registry.npmjs.org/cesium/-/cesium-${CESIUM_VERSION}.tgz', '/tmp/cesium.tgz')" \
 && echo "${CESIUM_SHA256}  /tmp/cesium.tgz" | sha256sum -c - \
 && mkdir -p /tmp/cesium && tar xzf /tmp/cesium.tgz -C /tmp/cesium package/Build/Cesium package/LICENSE.md \
 && mv /tmp/cesium/package/Build/Cesium /opt/cesium && mv /tmp/cesium/package/LICENSE.md /opt/cesium/LICENSE.md

# ---- アプリ ----
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    CESIUM_DIR=/opt/cesium \
    HOME=/tmp

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY --from=cesium /opt/cesium /opt/cesium
COPY app ./app

RUN useradd --create-home --uid 10001 appuser
USER appuser

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
