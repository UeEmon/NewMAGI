"""環境変数から設定を読み込む。秘密情報はコードに書かず .env で渡す。"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field


def _bool(value: str | None, default: bool) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    # LLM: "azure"（Microsoft Foundry / Azure OpenAI）または "mock"（APIキー無しの動作確認用）
    llm_provider: str = field(default_factory=lambda: os.getenv("LLM_PROVIDER", "azure"))
    # 埋め込み: "azure" または "local"（APIを使わない簡易n-gram埋め込み。開発・テスト用）
    embedding_provider: str = field(default_factory=lambda: os.getenv("EMBEDDING_PROVIDER", "azure"))

    # 例: https://<resource>.openai.azure.com/openai/v1/
    azure_openai_base_url: str = field(default_factory=lambda: os.getenv("AZURE_OPENAI_BASE_URL", ""))
    azure_openai_api_key: str = field(default_factory=lambda: os.getenv("AZURE_OPENAI_API_KEY", ""))
    # Foundry 上のデプロイ名（モデル名そのものではなく、自分で付けたデプロイ名）
    chat_deployment: str = field(default_factory=lambda: os.getenv("AZURE_OPENAI_CHAT_DEPLOYMENT", "gpt-5.6-terra"))
    embedding_deployment: str = field(
        default_factory=lambda: os.getenv("AZURE_OPENAI_EMBEDDING_DEPLOYMENT", "text-embedding-3-large")
    )
    # none / low / medium / high（空ならモデル既定）
    reasoning_effort: str = field(default_factory=lambda: os.getenv("REASONING_EFFORT", "low"))

    # --- 評価AI（ハルシネーション防止）---
    evaluation_enabled: bool = field(default_factory=lambda: _bool(os.getenv("EVALUATION_ENABLED"), True))
    # 生成とは別のデプロイ。既定は推論力の高い Sol
    eval_deployment: str = field(default_factory=lambda: os.getenv("AZURE_OPENAI_EVAL_DEPLOYMENT", "gpt-5.6-sol"))
    eval_reasoning_effort: str = field(default_factory=lambda: os.getenv("EVAL_REASONING_EFFORT", "medium"))
    # 評価AIを別リソース（別リージョン・別契約）に置く場合だけ設定。空なら生成と同じ接続先
    eval_base_url: str = field(default_factory=lambda: os.getenv("AZURE_OPENAI_EVAL_BASE_URL", ""))
    eval_api_key: str = field(default_factory=lambda: os.getenv("AZURE_OPENAI_EVAL_API_KEY", ""))
    # 評価で不合格・要修正のとき、指摘を渡して再生成する最大回数
    max_revisions: int = field(default_factory=lambda: int(os.getenv("MAX_REVISIONS", "1")))

    # --- 行動方針案（OOA）の多数決提案 ---
    # "デプロイ名:重視する視点" をカンマ区切りで。既定は3モデル×3視点
    ooa_panel: str = field(
        default_factory=lambda: os.getenv(
            "OOA_PANEL", "gpt-5.6-sol:確実性・安全重視,gpt-5.6-terra:迅速性重視,gpt-5.6-luna:資源効率・持続性重視"
        )
    )
    ooa_options_per_ai: int = field(default_factory=lambda: int(os.getenv("OOA_OPTIONS_PER_AI", "2")))

    qdrant_url: str = field(default_factory=lambda: os.getenv("QDRANT_URL", "http://qdrant:6333"))
    qdrant_collection: str = field(default_factory=lambda: os.getenv("QDRANT_COLLECTION", "gyomu"))

    gyomu_data_dir: str = field(default_factory=lambda: os.getenv("GYOMU_DATA_DIR", "/data/gyomu"))
    auto_ingest: bool = field(default_factory=lambda: _bool(os.getenv("AUTO_INGEST"), True))

    # 業務マッチングの最低スコア。これ未満なら「該当業務なし」と扱う
    # 未設定なら埋め込み方式ごとの既定値（azure: 0.30 / local: 0.15）
    match_min_score: float | None = field(
        default_factory=lambda: float(os.environ["MATCH_MIN_SCORE"]) if os.getenv("MATCH_MIN_SCORE") else None
    )

    # --- RAG 管理機能 ---
    # 管理画面（/admin）と管理APIのトークン。未設定なら管理機能は無効
    admin_token: str = field(default_factory=lambda: os.getenv("ADMIN_TOKEN", ""))
    # Qdrant 同梱の管理画面（ブラウザから開くURL）
    qdrant_dashboard_url: str = field(
        default_factory=lambda: os.getenv("QDRANT_DASHBOARD_URL", "http://localhost:6333/dashboard")
    )

    # --- GIS（CesiumJS）---
    cesium_dir: str = field(default_factory=lambda: os.getenv("CESIUM_DIR", "/opt/cesium"))
    # 任意。設定すると Cesium World Terrain（地形起伏）と OSM Buildings（3D建物）を表示する
    cesium_ion_token: str = field(default_factory=lambda: os.getenv("CESIUM_ION_TOKEN", ""))
    # 背景地図（プロンプトで「航空写真にして」などと切り替えられる）。
    # MAP_BASEMAPS に JSON で [{"name","url","credit","max_level"}] を渡すと差し替えられる。url=offline は同梱画像
    basemaps: list[dict] = field(default_factory=lambda: _basemaps())
    default_basemap: str = field(default_factory=lambda: os.getenv("MAP_DEFAULT_BASEMAP", "標準地図"))
    # 初期表示位置 "経度,緯度,高度m"（既定: 東京）
    map_home: str = field(default_factory=lambda: os.getenv("MAP_HOME", "139.7671,35.6812,30000"))

    @property
    def basemap_names(self) -> list[str]:
        return [b["name"] for b in self.basemaps]


_GSI_CREDIT = '<a href="https://maps.gsi.go.jp/development/ichiran.html">地理院タイル</a>'
DEFAULT_BASEMAPS = [
    {"name": "標準地図", "url": "https://cyberjapandata.gsi.go.jp/xyz/std/{z}/{x}/{y}.png", "credit": _GSI_CREDIT, "max_level": 18},
    {"name": "淡色地図", "url": "https://cyberjapandata.gsi.go.jp/xyz/pale/{z}/{x}/{y}.png", "credit": _GSI_CREDIT, "max_level": 18},
    {"name": "航空写真", "url": "https://cyberjapandata.gsi.go.jp/xyz/seamlessphoto/{z}/{x}/{y}.jpg", "credit": _GSI_CREDIT, "max_level": 18},
    {"name": "オフライン", "url": "offline", "credit": "Natural Earth II（CesiumJS同梱）", "max_level": 5},
]


def _basemaps() -> list[dict]:
    raw = os.getenv("MAP_BASEMAPS", "")
    return json.loads(raw) if raw else [dict(b) for b in DEFAULT_BASEMAPS]


def get_settings() -> Settings:
    return Settings()
