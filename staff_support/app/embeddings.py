"""テキスト埋め込み。Azure の埋め込みモデルか、API不要のローカル簡易版を選べる。"""

from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from typing import Protocol

from .azure_client import get_client
from .config import Settings

_KANA_ONLY = re.compile(r"[\u3040-\u309f\u30fc。、・ ]+")


class Embedder(Protocol):
    name: str
    default_min_score: float

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class AzureEmbedder:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.name = f"azure:{settings.embedding_deployment}"
        self.default_min_score = 0.30

    def embed(self, texts: list[str]) -> list[list[float]]:
        client = get_client(self.settings)
        vectors: list[list[float]] = []
        for i in range(0, len(texts), 64):
            batch = texts[i : i + 64]
            res = client.embeddings.create(model=self.settings.embedding_deployment, input=batch)
            vectors.extend(d.embedding for d in sorted(res.data, key=lambda d: d.index))
        return vectors


class LocalNgramEmbedder:
    """文字2-gram/3-gramのハッシュによる簡易埋め込み。

    日本語でも形態素解析なしで動く。精度は本番用の埋め込みモデルに劣るため、
    APIキーが無い環境での動作確認・テスト用。
    """

    def __init__(self, dim: int = 1024):
        self.dim = dim
        self.name = f"local-ngram-{dim}"
        self.default_min_score = 0.15

    def _vector(self, text: str) -> list[float]:
        text = unicodedata.normalize("NFKC", text).lower()
        text = re.sub(r"\s+", " ", text)
        counts: dict[int, float] = {}
        for n in (2, 3):
            for i in range(len(text) - n + 1):
                gram = text[i : i + n]
                if gram.strip() == "" or _KANA_ONLY.fullmatch(gram):
                    continue  # 助詞などひらがなだけのn-gramはノイズになるので除く
                h = int.from_bytes(hashlib.md5(gram.encode()).digest()[:8], "little") % self.dim
                counts[h] = counts.get(h, 0.0) + 1.0
        vec = [0.0] * self.dim
        for h, c in counts.items():
            vec[h] = 1.0 + math.log(c)
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(t) for t in texts]


def get_embedder(settings: Settings) -> Embedder:
    if settings.embedding_provider == "local":
        return LocalNgramEmbedder()
    if settings.embedding_provider == "azure":
        return AzureEmbedder(settings)
    raise ValueError(f"未知の EMBEDDING_PROVIDER: {settings.embedding_provider}")
