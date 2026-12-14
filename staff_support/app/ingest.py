"""業務内容ドキュメントをベクトルストアへ取り込む。

CLI:  python -m app.ingest [--recreate] [--data-dir DIR]
"""

from __future__ import annotations

import argparse
import logging

from .config import Settings, get_settings
from .documents import GyomuDoc, chunk_doc, load_docs
from .embeddings import Embedder, get_embedder
from .vectorstore import VectorStore, make_client

log = logging.getLogger(__name__)


def ingest(
    store: VectorStore, embedder: Embedder, data_dir: str, recreate: bool = False
) -> dict:
    docs = load_docs(data_dir)
    if not docs:
        raise ValueError(f"{data_dir} に業務ドキュメント(*.md)がありません")
    chunks = [c for d in docs for c in chunk_doc(d)]
    vectors = embedder.embed([c.text for c in chunks])
    store.ensure_collection(len(vectors[0]), embedder.name, recreate=recreate)
    # 更新時に古いチャンクが残らないよう業務単位で入れ替え、ファイルが消えた業務も索引から外す
    for gid in set(store.count_by_gyomu()) | {d.id for d in docs}:
        store.delete_gyomu(gid)
    store.upsert(chunks, vectors)
    log.info("取り込み完了: 業務 %d 件 / チャンク %d 件", len(docs), len(chunks))
    return {"gyomu": len(docs), "chunks": len(chunks), "embedder": embedder.name}


def index_doc(store: VectorStore, embedder: Embedder, doc: GyomuDoc) -> int:
    """1件の業務を索引し直す（管理画面での追加・編集用）。"""
    chunks = chunk_doc(doc)
    vectors = embedder.embed([c.text for c in chunks])
    store.ensure_collection(len(vectors[0]), embedder.name)
    store.delete_gyomu(doc.id)
    store.upsert(chunks, vectors)
    return len(chunks)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    p = argparse.ArgumentParser(description="業務内容をRAG用ベクトルストアへ取り込む")
    p.add_argument("--recreate", action="store_true", help="コレクションを作り直す")
    p.add_argument("--data-dir", default=None)
    args = p.parse_args()
    s: Settings = get_settings()
    store = VectorStore(make_client(s), s.qdrant_collection)
    print(ingest(store, get_embedder(s), args.data_dir or s.gyomu_data_dir, recreate=args.recreate))


if __name__ == "__main__":
    main()
