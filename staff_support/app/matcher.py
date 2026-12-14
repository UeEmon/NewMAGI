"""依頼文を業務内容にマッチングする（RAGの検索部分）。"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field

from .embeddings import Embedder
from .vectorstore import VectorStore


@dataclass
class Evidence:
    section: str
    text: str
    score: float


@dataclass
class GyomuMatch:
    gyomu_id: str
    name: str
    department: str
    score: float
    evidence: list[Evidence] = field(default_factory=list)
    matched_keywords: list[str] = field(default_factory=list)


def match_gyomu(
    store: VectorStore, embedder: Embedder, query: str, top_k: int = 3, per_gyomu: int = 3
) -> list[GyomuMatch]:
    """チャンク単位で検索し、業務ごとに集約してランキングする。

    業務スコア = 最上位チャンクのスコア + 0.1 × 2位以下のチャンクのスコア（最大2件）
               + キーワード一致ボーナス（業務ドキュメントの keywords が依頼文に含まれる数 × 0.05、上限0.15）。
    ベクトル検索（意味の近さ）と、業務担当者が登録したキーワードの両方を効かせるハイブリッド方式。
    """
    q = unicodedata.normalize("NFKC", query).lower()
    vector = embedder.embed([query])[0]
    hits = store.search(vector, limit=max(top_k * 8, 20))

    grouped: dict[str, GyomuMatch] = {}
    for score, payload in hits:
        gid = payload.get("gyomu_id", "")
        m = grouped.get(gid)
        if m is None:
            m = grouped[gid] = GyomuMatch(gid, payload.get("gyomu_name", ""), payload.get("department", ""), 0.0)
            m.matched_keywords = [k for k in payload.get("keywords", []) if k and k.lower() in q]
        if len(m.evidence) < per_gyomu:
            m.evidence.append(Evidence(payload.get("section", ""), payload.get("body", ""), float(score)))

    for m in grouped.values():
        scores = sorted((e.score for e in m.evidence), reverse=True)
        bonus = min(0.05 * len(m.matched_keywords), 0.15)
        m.score = round(scores[0] + 0.1 * sum(scores[1:3]) + bonus, 4)
    return sorted(grouped.values(), key=lambda m: m.score, reverse=True)[:top_k]
