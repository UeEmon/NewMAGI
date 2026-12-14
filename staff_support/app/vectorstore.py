"""Qdrant を使ったベクトルストア。"""

from __future__ import annotations

import uuid
from dataclasses import asdict

from qdrant_client import QdrantClient, models

from .config import Settings
from .documents import Chunk

_NS = uuid.UUID("6f1c2a52-8a1e-4b8e-9a51-6d1f0b8a4c11")


def make_client(settings: Settings) -> QdrantClient:
    if settings.qdrant_url == ":memory:":
        return QdrantClient(location=":memory:")
    return QdrantClient(url=settings.qdrant_url)


class VectorStore:
    def __init__(self, client: QdrantClient, collection: str):
        self.client = client
        self.collection = collection

    def ensure_collection(self, dim: int, embedder_name: str, recreate: bool = False) -> None:
        exists = self.client.collection_exists(self.collection)
        if exists and recreate:
            self.client.delete_collection(self.collection)
            exists = False
        if exists:
            info = self.client.get_collection(self.collection)
            current = info.config.params.vectors.size  # type: ignore[union-attr]
            if current != dim:
                raise ValueError(
                    f"コレクション '{self.collection}' の次元({current})と埋め込み({embedder_name}:{dim})が"
                    "一致しません。recreate=true で再取り込みしてください"
                )
            return
        self.client.create_collection(
            self.collection,
            vectors_config=models.VectorParams(size=dim, distance=models.Distance.COSINE),
            metadata={"embedder": embedder_name},
        )
        self.client.create_payload_index(self.collection, "gyomu_id", models.PayloadSchemaType.KEYWORD)

    def count(self) -> int:
        if not self.client.collection_exists(self.collection):
            return 0
        return self.client.count(self.collection).count

    def delete_gyomu(self, gyomu_id: str) -> None:
        self.client.delete(
            self.collection,
            points_selector=models.FilterSelector(
                filter=models.Filter(
                    must=[models.FieldCondition(key="gyomu_id", match=models.MatchValue(value=gyomu_id))]
                )
            ),
        )

    def count_by_gyomu(self) -> dict[str, int]:
        if not self.client.collection_exists(self.collection):
            return {}
        counts: dict[str, int] = {}
        offset = None
        while True:
            points, offset = self.client.scroll(
                self.collection, limit=256, offset=offset, with_payload=["gyomu_id"], with_vectors=False
            )
            for p in points:
                gid = (p.payload or {}).get("gyomu_id", "")
                counts[gid] = counts.get(gid, 0) + 1
            if offset is None:
                return counts

    def upsert(self, chunks: list[Chunk], vectors: list[list[float]]) -> None:
        points = [
            models.PointStruct(
                id=str(uuid.uuid5(_NS, f"{c.gyomu_id}:{c.index}")),
                vector=v,
                payload=asdict(c),
            )
            for c, v in zip(chunks, vectors, strict=True)
        ]
        self.client.upsert(self.collection, points=points, wait=True)

    def search(self, vector: list[float], limit: int) -> list[tuple[float, dict]]:
        res = self.client.query_points(self.collection, query=vector, limit=limit, with_payload=True)
        return [(p.score, p.payload or {}) for p in res.points]
