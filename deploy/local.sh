#!/usr/bin/env bash
# 端末の Docker Desktop（Mac / Windows の WSL / Linux）に配備する。
#
#   ./deploy/local.sh            CD が GHCR に配布した最新イメージを取得して起動
#   ./deploy/local.sh --build    手元のソースからビルドして起動（GHCR にログインできない場合など）
#   ./deploy/local.sh --down     停止
#
# GHCR のイメージが非公開の場合は、先に一度だけログインする:
#   echo <read:packages 権限のトークン> | docker login ghcr.io -u <GitHubユーザー名> --password-stdin
set -euo pipefail
cd "$(dirname "$0")/.."

MODE="${1:-pull}"
COMPOSE=(docker compose -f docker-compose.yml)

if ! docker info >/dev/null 2>&1; then
  echo "Docker が起動していません。Docker Desktop を起動してから再実行してください。" >&2
  exit 1
fi

if [ "$MODE" = "--down" ]; then
  "${COMPOSE[@]}" down
  exit 0
fi

# .env が無ければ、APIキー無しで動く設定（モック）で作る
if [ ! -f .env ]; then
  cp .env.example .env
  token="$(LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 32 || true)"
  sed -i.bak \
    -e 's/^LLM_PROVIDER=azure/LLM_PROVIDER=mock/' \
    -e 's/^EMBEDDING_PROVIDER=azure/EMBEDDING_PROVIDER=local/' \
    -e "s/^ADMIN_TOKEN=.*/ADMIN_TOKEN=${token}/" \
    -e "s/^APP_UID=.*/APP_UID=$(id -u)/" \
    -e "s/^APP_GID=.*/APP_GID=$(id -g)/" \
    .env && rm -f .env.bak
  echo ".env を作成しました（モック動作）。Foundry の接続情報を入れたら LLM_PROVIDER / EMBEDDING_PROVIDER を azure に戻してください。"
  echo "管理画面のトークン: ${token}"
fi

if [ "$MODE" = "--build" ]; then
  "${COMPOSE[@]}" up -d --build
else
  owner="$(git config --get remote.origin.url | sed -E 's#.*github.com[:/]([^/]+)/.*#\1#' | tr '[:upper:]' '[:lower:]')"
  export IMAGE="${IMAGE:-ghcr.io/${owner:-ueemon}/newmagi-staff-support}" IMAGE_TAG="${IMAGE_TAG:-latest}"
  COMPOSE+=(-f deploy/docker-compose.prod.yml)
  if ! "${COMPOSE[@]}" pull staff-support; then
    echo "イメージ ${IMAGE}:${IMAGE_TAG} を取得できません。docker login ghcr.io を行うか、--build で手元ビルドしてください。" >&2
    exit 1
  fi
  "${COMPOSE[@]}" up -d --no-build
fi

port="$(grep -E '^APP_PORT=' .env | cut -d= -f2)"
port="${port:-8000}"
printf '起動確認中'
for _ in $(seq 1 30); do
  if curl -fsS "http://localhost:${port}/health" >/dev/null 2>&1; then
    echo
    echo "起動しました"
    echo "  幕僚支援画面:   http://localhost:${port}"
    echo "  RAG管理画面:    http://localhost:${port}/admin"
    echo "  Qdrant管理画面: http://localhost:6333/dashboard"
    exit 0
  fi
  printf '.'
  sleep 2
done
echo
echo "起動を確認できませんでした。docker compose logs staff-support を確認してください。" >&2
exit 1
