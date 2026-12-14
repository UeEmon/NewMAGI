"""幕僚支援 API（FastAPI）。"""

from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from openai import OpenAIError
from pydantic import BaseModel, Field

from . import ai_settings
from .admin import build_router as build_admin_router
from .azure_client import AzureConfigError
from .config import Settings, get_settings
from .documents import load_docs
from .embeddings import Embedder, get_embedder
from .ingest import ingest
from .matcher import match_gyomu
from .ooa import run_ooa
from .staff import run_staff_support
from .vectorstore import VectorStore, make_client

log = logging.getLogger("staff_support")
logging.basicConfig(level=logging.INFO)

STATIC_DIR = Path(__file__).parent / "static"


class State:
    base_settings: Settings
    settings: Settings
    store: VectorStore
    embedder: Embedder


state = State()


def _wait_for_store(store: VectorStore, attempts: int = 30) -> None:
    for i in range(attempts):
        try:
            store.client.get_collections()
            return
        except Exception as e:  # Qdrant の起動待ち
            if i == attempts - 1:
                raise
            log.info("Qdrant 接続待ち (%s)", e.__class__.__name__)
            time.sleep(2)


def init_state(settings: Settings | None = None) -> None:
    base = settings or get_settings()
    state.base_settings = base
    try:  # 管理画面（生成AI設定）で変更した値で .env の値を上書き
        state.settings = ai_settings.apply(base, ai_settings.load_overrides())
    except (OSError, ValueError, TypeError):
        log.exception("生成AI設定ファイルを読めません。.env の値で起動します")
        state.settings = base
    state.store = VectorStore(make_client(state.settings), state.settings.qdrant_collection)
    state.embedder = get_embedder(state.settings)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not hasattr(state, "store"):
        init_state()
    _wait_for_store(state.store)
    if state.settings.auto_ingest and state.store.count() == 0:
        try:
            log.info("初回起動: 業務内容を取り込みます %s", ingest(state.store, state.embedder, state.settings.gyomu_data_dir))
        except Exception:
            log.exception("自動取り込みに失敗しました。管理画面（/admin）の「全体を再索引」で再実行できます")
    yield


app = FastAPI(title="NewMAGI 幕僚支援", version="0.1.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
app.include_router(build_admin_router(state))
_cesium_dir = Path(get_settings().cesium_dir)
if _cesium_dir.is_dir():  # Docker イメージ内に同梱した CesiumJS を配信する
    app.mount("/cesium", StaticFiles(directory=_cesium_dir), name="cesium")
else:
    log.warning("CesiumJS が %s にありません。地図は表示されません（Docker で起動してください）", _cesium_dir)


class MatchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=4000)
    top_k: int = Field(default=3, ge=1, le=10)


class Turn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=16000)


class MapPoint(BaseModel):
    lon: float = Field(ge=-180, le=180)
    lat: float = Field(ge=-90, le=90)
    label: str = Field(default="", max_length=100)


class MapState(BaseModel):
    basemap: str = Field(default="", max_length=50)
    mode: Literal["3D", "2D"] = "3D"
    features: list[str] = Field(default_factory=list, max_length=200)


class StaffRequest(BaseModel):
    request: str = Field(min_length=1, max_length=8000, description="指示・相談・状況報告などの依頼文")
    top_k: int = Field(default=3, ge=1, le=10)
    history: list[Turn] = Field(default_factory=list, max_length=20, description="それまでの対話")
    points: list[MapPoint] = Field(default_factory=list, max_length=50, description="地図で指定した地点")
    map_state: MapState | None = Field(default=None, description="画面の地図の現在の状態")


def _min_score() -> float:
    s = state.settings.match_min_score
    return s if s is not None else state.embedder.default_min_score


def _matches(query: str, top_k: int):
    if state.store.count() == 0:
        raise HTTPException(409, "業務内容が未取り込みです。管理画面（/admin）で再索引してください")
    try:
        all_matches = match_gyomu(state.store, state.embedder, query, top_k=top_k)
    except AzureConfigError as e:
        raise HTTPException(503, str(e)) from e
    except OpenAIError as e:
        raise HTTPException(502, f"埋め込みAPIの呼び出しに失敗しました: {e}") from e
    relevant = [m for m in all_matches if m.score >= _min_score()]
    return relevant, all_matches


@app.get("/health")
def health():
    return {
        "status": "ok",
        "llm_provider": state.settings.llm_provider,
        "chat_deployment": state.settings.chat_deployment if state.settings.llm_provider == "azure" else None,
        "eval_deployment": state.settings.eval_deployment
        if state.settings.llm_provider == "azure" and state.settings.evaluation_enabled
        else None,
        "embedder": state.embedder.name,
        "chunks": state.store.count(),
    }


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/admin")
def admin_page():
    return FileResponse(STATIC_DIR / "admin.html")


@app.get("/api/config")
def api_config():
    """画面（CesiumJS）用の設定。Ion トークンはブラウザで使うため画面に渡す。"""
    s = state.settings
    lon, lat, height = (float(v) for v in s.map_home.split(","))
    return {
        "cesium_ion_token": s.cesium_ion_token,
        "basemaps": s.basemaps,
        "default_basemap": s.default_basemap if s.default_basemap in s.basemap_names else s.basemap_names[0],
        "home": {"lon": lon, "lat": lat, "height": height},
    }


@app.get("/api/gyomu")
def api_gyomu():
    docs = load_docs(state.settings.gyomu_data_dir)
    return [{"id": d.id, "name": d.name, "department": d.department, "keywords": d.keywords} for d in docs]


@app.post("/api/match")
def api_match(req: MatchRequest):
    relevant, all_matches = _matches(req.query, req.top_k)
    return {
        "matches": [asdict(m) for m in relevant],
        "below_threshold": [asdict(m) for m in all_matches if m not in relevant],
        "min_score": _min_score(),
    }


@app.post("/api/ooa")
def api_ooa(req: StaffRequest):
    """行動方針案（OOA）: 3つのAIが並列に案を出し、相互の順位投票で候補順を決める。"""
    prev_user = next((t.content for t in reversed(req.history) if t.role == "user"), "")
    relevant, _ = _matches(f"{prev_user}\n{req.request}".strip(), req.top_k)
    docs = {d.id: d for d in load_docs(state.settings.gyomu_data_dir)}
    try:
        result = run_ooa(
            state.settings,
            req.request,
            relevant,
            docs,
            points=[p.model_dump() for p in req.points],
            map_state=req.map_state.model_dump() if req.map_state else None,
        )
    except AzureConfigError as e:
        raise HTTPException(503, str(e)) from e
    except OpenAIError as e:
        raise HTTPException(502, f"GPTの呼び出しに失敗しました: {e}") from e
    except ValueError as e:
        raise HTTPException(500, str(e)) from e
    return {**result, "retrieved": [asdict(m) for m in relevant]}


@app.post("/api/staff-support")
def api_staff_support(req: StaffRequest):
    # 続きの質問（「その場合の連絡先は？」など）でも業務を外さないよう、直前の依頼も検索語に含める
    prev_user = next((t.content for t in reversed(req.history) if t.role == "user"), "")
    relevant, _ = _matches(f"{prev_user}\n{req.request}".strip(), req.top_k)
    try:
        docs = {d.id: d for d in load_docs(state.settings.gyomu_data_dir)}
        result = run_staff_support(
            state.settings,
            req.request,
            relevant,
            docs,
            history=[t.model_dump() for t in req.history],
            points=[p.model_dump() for p in req.points],
            map_state=req.map_state.model_dump() if req.map_state else None,
        )
    except AzureConfigError as e:
        raise HTTPException(503, str(e)) from e
    except OpenAIError as e:
        raise HTTPException(502, f"GPTの呼び出しに失敗しました: {e}") from e
    azure = state.settings.llm_provider == "azure"
    return {
        **result,  # answer / evaluation / attempts
        "retrieved": [asdict(m) for m in relevant],
        "model": state.settings.chat_deployment if azure else "mock",
        "eval_model": state.settings.eval_deployment if azure and state.settings.evaluation_enabled else "rules",
    }
