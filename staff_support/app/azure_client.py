"""Microsoft Foundry（Azure OpenAI）v1 API のクライアント。

Azure の v1 エンドポイントは OpenAI 互換のため、公式 `openai` パッケージの
`OpenAI` クライアントに base_url と API キーを渡して使う。
"""

from __future__ import annotations

from functools import lru_cache

from openai import OpenAI

from .config import Settings


class AzureConfigError(RuntimeError):
    pass


@lru_cache(maxsize=4)
def _client(base_url: str, api_key: str) -> OpenAI:
    return OpenAI(base_url=base_url, api_key=api_key)


def get_client(settings: Settings, evaluator: bool = False) -> OpenAI:
    base_url = settings.azure_openai_base_url
    api_key = settings.azure_openai_api_key
    if evaluator and settings.eval_base_url:
        base_url, api_key = settings.eval_base_url, settings.eval_api_key or api_key
    if not base_url or not api_key:
        raise AzureConfigError(
            "AZURE_OPENAI_BASE_URL と AZURE_OPENAI_API_KEY を .env に設定してください"
            "（APIを使わずに試す場合は LLM_PROVIDER=mock / EMBEDDING_PROVIDER=local）"
        )
    if not base_url.endswith("/"):
        base_url += "/"
    return _client(base_url, api_key)
