"""生成AIの設定（画面から変更できる項目）の保存・読み込み・接続テスト。

.env の値を初期値とし、管理画面で変更した値だけを JSON ファイル（既定: /data/config/ai_settings.json）に
保存して上書きする。API キーは保存はするが画面には返さない（設定済みかどうかと末尾4文字だけ返す）。
"""

from __future__ import annotations

import dataclasses
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from openai import OpenAI

from .config import Settings

EFFORTS = ["", "none", "low", "medium", "high"]

# 項目名 -> (種類, 表示名, 選択肢など)
FIELDS: dict[str, dict[str, Any]] = {
    "llm_provider": {"type": "enum", "label": "生成AIの動作", "choices": ["azure", "mock"]},
    "azure_openai_base_url": {"type": "url", "label": "接続先（Foundry v1 エンドポイント）"},
    "azure_openai_api_key": {"type": "secret", "label": "APIキー"},
    "chat_deployment": {"type": "str", "label": "生成AIのデプロイ名"},
    "reasoning_effort": {"type": "enum", "label": "生成AIの推論の深さ", "choices": EFFORTS},
    "evaluation_enabled": {"type": "bool", "label": "評価AIを使う"},
    "eval_deployment": {"type": "str", "label": "評価AIのデプロイ名"},
    "eval_reasoning_effort": {"type": "enum", "label": "評価AIの推論の深さ", "choices": EFFORTS},
    "eval_base_url": {"type": "url", "label": "評価AIの接続先（別リソースの場合のみ）"},
    "eval_api_key": {"type": "secret", "label": "評価AIのAPIキー（別リソースの場合のみ）"},
    "max_revisions": {"type": "int", "label": "評価不合格時の再生成回数", "min": 0, "max": 3},
    "ooa_panel": {"type": "str", "label": "行動方針案の3AI（デプロイ名:視点 をカンマ区切り）"},
    "ooa_options_per_ai": {"type": "int", "label": "1つのAIが出す案の数", "min": 1, "max": 4},
    "embedding_provider": {"type": "enum", "label": "埋め込み（RAG検索）の方式", "choices": ["azure", "local"]},
    "embedding_deployment": {"type": "str", "label": "埋め込みのデプロイ名"},
    "match_min_score": {"type": "float_or_none", "label": "業務マッチングの最低スコア（空なら既定）", "min": 0.0, "max": 1.0},
}
SECRETS = {k for k, v in FIELDS.items() if v["type"] == "secret"}
EMBEDDING_KEYS = {"embedding_provider", "embedding_deployment", "azure_openai_base_url", "azure_openai_api_key"}


def settings_file() -> Path:
    return Path(os.getenv("AI_SETTINGS_FILE", "/data/config/ai_settings.json"))


def load_overrides(path: Path | None = None) -> dict:
    path = path or settings_file()
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {k: v for k, v in data.items() if k in FIELDS}


def save_overrides(overrides: dict, path: Path | None = None) -> None:
    path = path or settings_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(overrides, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)  # API キーを含むため本人のみ読める
    tmp.replace(path)


def apply(base: Settings, overrides: dict) -> Settings:
    return dataclasses.replace(base, **{k: v for k, v in overrides.items() if k in FIELDS})


class SettingsError(ValueError):
    pass


def validate(changes: dict) -> dict:
    """画面から来た値を型・範囲で検証して正規化する。"""
    out: dict = {}
    for key, value in changes.items():
        spec = FIELDS.get(key)
        if spec is None:
            raise SettingsError(f"変更できない項目です: {key}")
        t = spec["type"]
        label = spec["label"]
        if t == "enum":
            if value not in spec["choices"]:
                raise SettingsError(f"{label}: {spec['choices']} のいずれかにしてください")
        elif t == "bool":
            if not isinstance(value, bool):
                raise SettingsError(f"{label}: true / false で指定してください")
        elif t == "int":
            if not isinstance(value, int) or isinstance(value, bool) or not spec["min"] <= value <= spec["max"]:
                raise SettingsError(f"{label}: {spec['min']}〜{spec['max']} の整数にしてください")
        elif t == "float_or_none":
            if value in (None, ""):
                value = None
            elif not isinstance(value, (int, float)) or not spec["min"] <= value <= spec["max"]:
                raise SettingsError(f"{label}: {spec['min']}〜{spec['max']} の数値か空欄にしてください")
            else:
                value = float(value)
        elif t == "url":
            value = str(value).strip()
            if value and not value.startswith("https://"):
                raise SettingsError(f"{label}: https:// で始まるURLにしてください")
            if value and not value.endswith("/"):
                value += "/"
        else:  # str / secret
            value = str(value).strip()
            if len(value) > 2000:
                raise SettingsError(f"{label}: 長すぎます")
        out[key] = value
    if "ooa_panel" in out:
        from .ooa import parse_panel

        try:
            parse_panel(out["ooa_panel"])
        except ValueError as e:
            raise SettingsError(str(e)) from e
    return out


def public_view(s: Settings, overrides: dict) -> dict:
    """画面に返す設定。API キーは伏せる。"""
    values = {}
    for key in FIELDS:
        v = getattr(s, key)
        if key in SECRETS:
            values[key] = {"set": bool(v), "hint": f"…{v[-4:]}" if v and len(v) >= 8 else ("設定済み" if v else "")}
        else:
            values[key] = v
    return {
        "fields": FIELDS,
        "values": values,
        "overridden": sorted(overrides),  # 画面で変更済み（.env より優先）の項目
        "file": str(settings_file()),
    }


# ---------------------------------------------------------------- 接続テスト


def _client(base_url: str, api_key: str) -> OpenAI:
    from . import azure_client

    return azure_client._client(base_url if base_url.endswith("/") else base_url + "/", api_key)


def connection_test(s: Settings) -> list[dict]:
    """各デプロイに最小限のリクエストを送り、応答の可否と所要時間を返す。"""
    if s.llm_provider == "mock" and s.embedding_provider == "local":
        return [{"target": "モック動作", "deployment": "-", "ok": True, "ms": 0, "detail": "APIは使いません"}]
    if not s.azure_openai_base_url or not s.azure_openai_api_key:
        return [{"target": "接続先", "deployment": "-", "ok": False, "ms": 0, "detail": "接続先URLとAPIキーを設定してください"}]

    jobs: list[tuple[str, str, str, str, str]] = []  # (表示, 種類, デプロイ, url, key)
    main = (s.azure_openai_base_url, s.azure_openai_api_key)
    if s.llm_provider == "azure":
        jobs.append(("生成AI", "chat", s.chat_deployment, *main))
        if s.evaluation_enabled:
            ev = (s.eval_base_url, s.eval_api_key or s.azure_openai_api_key) if s.eval_base_url else main
            jobs.append(("評価AI", "chat", s.eval_deployment, *ev))
        from .ooa import parse_panel

        for p in parse_panel(s.ooa_panel):
            jobs.append((f"行動方針案 {p.name}（{p.perspective}）", "chat", p.deployment, *main))
    if s.embedding_provider == "azure":
        jobs.append(("埋め込み", "embed", s.embedding_deployment, *main))

    def run(job):
        label, kind, dep, url, key = job
        t0 = time.monotonic()
        try:
            c = _client(url, key)
            if kind == "embed":
                r = c.embeddings.create(model=dep, input=["接続テスト"])
                detail = f"{len(r.data[0].embedding)} 次元"
            else:
                r = c.responses.create(model=dep, input="「OK」とだけ答えてください。", max_output_tokens=64)
                detail = f"応答: {(r.output_text or '').strip()[:20] or '(空)'}（{r.model}）"
            ok = True
        except Exception as e:  # 認証・デプロイ名違い・ネットワークなど
            ok, detail = False, f"{e.__class__.__name__}: {str(e)[:200]}"
        return {"target": label, "deployment": dep, "ok": ok, "ms": round((time.monotonic() - t0) * 1000), "detail": detail}

    with ThreadPoolExecutor(max_workers=min(8, len(jobs))) as ex:
        return list(ex.map(run, jobs))
