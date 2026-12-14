"""RAG 管理機能（業務内容ドキュメントの登録・編集・削除・再索引・検索テスト）。

ファイル変換には Microsoft の OSS「MarkItDown」を使い、PDF / Word / Excel / PowerPoint などを
Markdown に変換して業務ドキュメントの下書きにする。ベクトルDB（Qdrant）の中身は Qdrant 同梱の
OSS 管理画面（Web UI）でも確認できる。
"""

from __future__ import annotations

import hmac
import io
import logging
import time
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, File, Header, HTTPException, UploadFile
from pydantic import BaseModel, Field

from . import ai_settings
from .documents import ID_PATTERN, load_docs, parse_doc
from .embeddings import get_embedder
from .ingest import index_doc, ingest

if TYPE_CHECKING:
    from .main import State

log = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
CONVERTIBLE = {".pdf", ".docx", ".xlsx", ".xls", ".pptx", ".html", ".htm", ".csv", ".json", ".xml", ".txt", ".md"}


class DocIn(BaseModel):
    markdown: str = Field(min_length=1, max_length=200_000, description="front matter 付きの Markdown")

class ConvertOut(BaseModel):
    filename: str
    markdown: str

class ReindexIn(BaseModel):
    recreate: bool = False

class AiSettingsIn(BaseModel):
    changes: dict = Field(default_factory=dict, description="変更する項目（API キーは変えるときだけ送る）")
    reset: list[str] = Field(default_factory=list, description=".env の値に戻す項目")


class SearchIn(BaseModel):
    query: str = Field(min_length=1, max_length=4000)
    top_k: int = Field(default=5, ge=1, le=20)


def build_router(state: "State") -> APIRouter:
    def require_admin(x_admin_token: str = Header(default=""), authorization: str = Header(default="")) -> None:
        expected = state.settings.admin_token
        if not expected:
            raise HTTPException(503, "管理機能を使うには .env の ADMIN_TOKEN を設定してください")
        given = x_admin_token or authorization.removeprefix("Bearer ").strip()
        if not hmac.compare_digest(given.encode(), expected.encode()):
            raise HTTPException(401, "管理トークンが違います")

    router = APIRouter(prefix="/api/admin", tags=["RAG管理"], dependencies=[Depends(require_admin)])

    def write_file(path: Path, text: str) -> None:
        try:
            path.write_text(text, encoding="utf-8")
        except OSError as e:
            raise HTTPException(
                500, f"{path.name} に書き込めません（{e.strerror}）。data/gyomu の所有者と .env の APP_UID/APP_GID を確認してください"
            ) from e

    def data_dir() -> Path:
        return Path(state.settings.gyomu_data_dir)

    def docs_by_id():
        try:
            return {d.id: d for d in load_docs(data_dir())}
        except ValueError as e:
            raise HTTPException(500, f"業務ドキュメントの読み込みに失敗しました: {e}") from e

    def backup(path: Path, reason: str) -> None:
        """編集・削除の前に元ファイルを .trash へ退避する（誤操作からの復旧用）。"""
        trash = data_dir() / ".trash"
        try:
            trash.mkdir(exist_ok=True)
        except OSError as e:
            raise HTTPException(500, f"退避フォルダを作れません（{e.strerror}）。data/gyomu の書き込み権限を確認してください") from e
        dest = trash / f"{path.stem}.{time.strftime('%Y%m%d-%H%M%S')}.{reason}.md"
        write_file(dest, path.read_text(encoding="utf-8"))

    def validate(markdown: str):
        try:
            doc = parse_doc(markdown, source="(入力)")
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        if not ID_PATTERN.fullmatch(doc.id):
            raise HTTPException(400, "業務IDは英数字・ハイフン・アンダースコア（40文字以内）にしてください")
        if not doc.sections:
            raise HTTPException(400, "本文（## 見出し と内容）がありません")
        return doc

    # ------------------------------------------------------------ 生成AI設定

    @router.get("/ai-settings")
    def get_ai_settings():
        return ai_settings.public_view(state.settings, ai_settings.load_overrides())

    def merged(changes: dict) -> tuple[dict, dict]:
        try:
            clean = ai_settings.validate(changes)
        except ai_settings.SettingsError as e:
            raise HTTPException(400, str(e)) from e
        overrides = {**ai_settings.load_overrides(), **clean}
        return clean, overrides

    @router.put("/ai-settings")
    def put_ai_settings(body: AiSettingsIn):
        clean, overrides = merged(body.changes)
        if unknown := set(body.reset) - set(ai_settings.FIELDS):
            raise HTTPException(400, f"変更できない項目です: {sorted(unknown)}")
        for key in body.reset:  # 画面での変更を取り消して .env の値に戻す
            overrides.pop(key, None)
        new = ai_settings.apply(state.base_settings, overrides)
        try:
            ai_settings.save_overrides(overrides)
        except OSError as e:
            raise HTTPException(500, f"設定を保存できません（{e.strerror}）。data/config の書き込み権限を確認してください") from e
        old_embedder = state.embedder.name
        state.settings = new
        state.embedder = get_embedder(new)
        needs_reindex = state.embedder.name != old_embedder
        log.info("生成AI設定を更新: %s", sorted(set(clean) | set(body.reset)))
        return {**ai_settings.public_view(new, overrides), "needs_reindex": needs_reindex}

    @router.post("/ai-settings/test")
    def test_ai_settings(body: AiSettingsIn):
        """保存前の値でも試せるよう、入力中の変更を重ねた設定で接続テストする（保存はしない）。"""
        _, overrides = merged(body.changes)
        for key in body.reset:
            overrides.pop(key, None)
        return {"results": ai_settings.connection_test(ai_settings.apply(state.base_settings, overrides))}

    @router.get("/stats")
    def stats():
        docs = docs_by_id()
        counts = state.store.count_by_gyomu()
        return {
            "gyomu": len(docs),
            "chunks": state.store.count(),
            "embedder": state.embedder.name,
            "collection": state.settings.qdrant_collection,
            "not_indexed": sorted(set(docs) - set(counts)),
            "orphan_in_index": sorted(set(counts) - set(docs)),
            "qdrant_dashboard": state.settings.qdrant_dashboard_url,
        }

    @router.get("/docs")
    def list_docs():
        counts = state.store.count_by_gyomu()
        out = []
        for d in docs_by_id().values():
            path = data_dir() / d.source
            out.append(
                {
                    "id": d.id,
                    "name": d.name,
                    "department": d.department,
                    "keywords": d.keywords,
                    "file": d.source,
                    "sections": [s.title for s in d.sections],
                    "chunks": counts.get(d.id, 0),
                    "updated_at": time.strftime("%Y-%m-%d %H:%M", time.localtime(path.stat().st_mtime)),
                }
            )
        return out

    @router.get("/docs/{gyomu_id}")
    def get_doc(gyomu_id: str):
        d = docs_by_id().get(gyomu_id)
        if not d:
            raise HTTPException(404, "該当する業務がありません")
        return {"id": d.id, "file": d.source, "markdown": (data_dir() / d.source).read_text(encoding="utf-8")}

    @router.post("/docs", status_code=201)
    def create_doc(body: DocIn):
        doc = validate(body.markdown)
        if doc.id in docs_by_id():
            raise HTTPException(409, f"業務ID {doc.id} は既にあります")
        path = data_dir() / f"{doc.id}.md"
        write_file(path, body.markdown)
        n = index_doc(state.store, state.embedder, doc)
        log.info("業務を追加: %s（チャンク %d）", doc.id, n)
        return {"id": doc.id, "file": path.name, "chunks": n}

    @router.put("/docs/{gyomu_id}")
    def update_doc(gyomu_id: str, body: DocIn):
        current = docs_by_id().get(gyomu_id)
        if not current:
            raise HTTPException(404, "該当する業務がありません")
        doc = validate(body.markdown)
        if doc.id != gyomu_id:
            raise HTTPException(400, "業務IDは変更できません（新規登録して古い方を削除してください）")
        path = data_dir() / current.source
        backup(path, "edit")
        write_file(path, body.markdown)
        n = index_doc(state.store, state.embedder, doc)
        log.info("業務を更新: %s（チャンク %d）", doc.id, n)
        return {"id": doc.id, "file": current.source, "chunks": n}

    @router.delete("/docs/{gyomu_id}")
    def delete_doc(gyomu_id: str):
        current = docs_by_id().get(gyomu_id)
        if not current:
            raise HTTPException(404, "該当する業務がありません")
        path = data_dir() / current.source
        backup(path, "delete")
        try:
            path.unlink()
        except OSError as e:
            raise HTTPException(500, f"{path.name} を削除できません（{e.strerror}）") from e
        state.store.delete_gyomu(gyomu_id)
        log.info("業務を削除: %s", gyomu_id)
        return {"id": gyomu_id, "deleted": True}

    @router.post("/convert", response_model=ConvertOut)
    async def convert(file: UploadFile = File(...)):
        """アップロードされた文書を MarkItDown で Markdown に変換して返す（保存はしない）。"""
        suffix = Path(file.filename or "").suffix.lower()
        if suffix not in CONVERTIBLE:
            raise HTTPException(400, f"対応していない形式です: {suffix or '不明'}（対応: {', '.join(sorted(CONVERTIBLE))}）")
        data = await file.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "ファイルが大きすぎます（20MBまで）")
        try:
            from markitdown import MarkItDown, StreamInfo

            result = MarkItDown(enable_plugins=False).convert_stream(
                io.BytesIO(data), stream_info=StreamInfo(extension=suffix, filename=file.filename)
            )
        except Exception as e:  # 変換ライブラリの例外は多岐にわたる
            log.exception("変換に失敗: %s", file.filename)
            raise HTTPException(422, f"変換に失敗しました: {e.__class__.__name__}") from e
        return ConvertOut(filename=file.filename or "", markdown=result.markdown)

    @router.post("/reindex")
    def reindex(body: ReindexIn):
        try:
            return ingest(state.store, state.embedder, str(data_dir()), recreate=body.recreate)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @router.post("/search")
    def search(body: SearchIn):
        """検索テスト。しきい値未満も含めて、業務ごとのスコアと根拠チャンクを返す。"""
        from .matcher import match_gyomu

        matches = match_gyomu(state.store, state.embedder, body.query, top_k=body.top_k)
        threshold = state.settings.match_min_score
        threshold = threshold if threshold is not None else state.embedder.default_min_score
        return {"min_score": threshold, "matches": [{**asdict(m), "passed": m.score >= threshold} for m in matches]}

    return router
