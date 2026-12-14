"""Azure（Foundry v1 API）経路のリクエスト形式を、偽のHTTPサーバで確認する。"""

import json

import httpx
from openai import OpenAI

from app import azure_client
from app.config import Settings
from app.embeddings import AzureEmbedder
from app.matcher import GyomuMatch
from app.staff import RESPONSE_SCHEMA, generate

ANSWER = {
    "situation_summary": "要約",
    "matched_gyomu": [{"id": "G-004", "name": "情報セキュリティ事案対応", "reason": "紛失", "confidence": "高"}],
    "recommended_actions": [{"step": "第一報", "owner": "情報システム課", "timing": "直ちに"}],
    "points_to_confirm": [],
    "risks": [],
    "draft_report": "報告",
    "map_features": [],
    "map_commands": [],
}


def _fake(monkeypatch, seen):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append((request.url.path, request.headers.get("authorization"), body))
        if request.url.path.endswith("/embeddings"):
            data = [{"object": "embedding", "index": i, "embedding": [0.1, 0.2, 0.3]} for i in range(len(body["input"]))]
            return httpx.Response(200, json={"object": "list", "data": data, "model": body["model"], "usage": {"prompt_tokens": 1, "total_tokens": 1}})
        return httpx.Response(
            200,
            json={
                "id": "resp_1", "object": "response", "created_at": 0, "model": body["model"], "status": "completed",
                "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
                "output": [{"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
                            "content": [{"type": "output_text", "text": json.dumps(ANSWER), "annotations": []}]}],
            },
        )

    def fake_client(base_url, api_key):
        return OpenAI(base_url=base_url, api_key=api_key, http_client=httpx.Client(transport=httpx.MockTransport(handler)))

    monkeypatch.setattr(azure_client, "_client", fake_client)


def _settings(**kw):
    base = dict(
        llm_provider="azure",
        azure_openai_base_url="https://example.openai.azure.com/openai/v1",
        azure_openai_api_key="test-key",
        chat_deployment="gpt-5.6-terra",
        reasoning_effort="low",
    )
    base.update(kw)
    return Settings(**base)


def test_responses_call(monkeypatch):
    seen = []
    _fake(monkeypatch, seen)
    m = GyomuMatch("G-004", "情報セキュリティ事案対応", "情報システム課", 0.5)
    out = generate(_settings(), "USB紛失", [m], history=[{"role": "user", "content": "前の質問"}], points=[{"lon": 139.7, "lat": 35.6, "label": "A"}])
    assert out == ANSWER
    path, auth, body = seen[0]
    assert path == "/openai/v1/responses"
    assert auth == "Bearer test-key"
    assert body["model"] == "gpt-5.6-terra"
    assert body["reasoning"] == {"effort": "low"}
    assert body["text"]["format"]["type"] == "json_schema"
    assert body["text"]["format"]["schema"] == RESPONSE_SCHEMA
    assert body["input"][0] == {"role": "user", "content": "前の質問"}
    assert "経度 139.700000" in body["input"][-1]["content"]
    assert "G-004" in body["input"][-1]["content"]


def test_embeddings_call(monkeypatch):
    seen = []
    _fake(monkeypatch, seen)
    vecs = AzureEmbedder(_settings(embedding_deployment="text-embedding-3-large")).embed(["a", "b"])
    assert vecs == [[0.1, 0.2, 0.3]] * 2
    assert seen[0][0] == "/openai/v1/embeddings"
    assert seen[0][2]["model"] == "text-embedding-3-large"


def test_schema_is_strict_compatible():
    """Structured Outputs の strict モードでは全オブジェクトで required=全プロパティ、additionalProperties=false が必要。"""

    def walk(node):
        if node.get("type") == "object":
            assert node["additionalProperties"] is False
            assert set(node["required"]) == set(node["properties"])
            for child in node["properties"].values():
                walk(child)
        elif node.get("type") == "array":
            walk(node["items"])

    walk(RESPONSE_SCHEMA)


def _resp(model, payload):
    return httpx.Response(
        200,
        json={
            "id": "resp_x", "object": "response", "created_at": 0, "model": model, "status": "completed",
            "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
            "output": [{"type": "message", "id": "m", "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "text": json.dumps(payload, ensure_ascii=False), "annotations": []}]}],
        },
    )


def test_generate_evaluate_revise_loop(monkeypatch):
    """1回目は存在しない業務IDを捏造 → ルール検査と評価AIが指摘 → 指摘付きで再生成 → 合格。"""
    from app.staff import run_staff_support

    bad = {**ANSWER, "matched_gyomu": [{"id": "G-999", "name": "架空業務", "reason": "", "confidence": "高"}]}
    gen_outputs = [bad, ANSWER]
    eval_outputs = [
        {"verdict": "要修正", "grounding_score": 40, "issues": [{"field": "draft_report", "problem": "資料に無い期限", "severity": "中", "evidence": "資料に記載なし"}], "summary": "要修正"},
        {"verdict": "合格", "grounding_score": 95, "issues": [], "summary": "問題なし"},
    ]
    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        if body["model"] == "gpt-5.6-sol":
            return _resp(body["model"], eval_outputs.pop(0))
        return _resp(body["model"], gen_outputs.pop(0))

    monkeypatch.setattr(
        azure_client, "_client",
        lambda base_url, api_key: OpenAI(base_url=base_url, api_key=api_key, http_client=httpx.Client(transport=httpx.MockTransport(handler))),
    )
    m = GyomuMatch("G-004", "情報セキュリティ事案対応", "情報システム課", 0.5)
    out = run_staff_support(_settings(eval_deployment="gpt-5.6-sol", max_revisions=1), "USB紛失", [m])

    assert [c["model"] for c in calls] == ["gpt-5.6-terra", "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-sol"]
    assert out["answer"] == ANSWER
    assert out["evaluation"]["verdict"] == "合格"
    assert [a["verdict"] for a in out["attempts"]] == ["要修正", "合格"]
    # 1回目の評価には機械検査の指摘（G-999）が含まれ、2回目の生成に渡されている
    assert "G-999" in calls[1]["input"]
    feedback = calls[2]["input"][-1]["content"]
    assert "評価AIからの指摘" in feedback and "G-999" in feedback and "資料に無い期限" in feedback


def test_rule_issue_overrides_evaluator_pass(monkeypatch):
    from app.evaluator import evaluate

    def handler(request):
        return _resp("gpt-5.6-sol", {"verdict": "合格", "grounding_score": 90, "issues": [], "summary": ""})

    monkeypatch.setattr(
        azure_client, "_client",
        lambda base_url, api_key: OpenAI(base_url=base_url, api_key=api_key, http_client=httpx.Client(transport=httpx.MockTransport(handler))),
    )
    bad = {**ANSWER, "matched_gyomu": [{"id": "G-999", "name": "x", "reason": "", "confidence": "高"}]}
    res = evaluate(_settings(), "入力", bad, {"G-004"}, [])
    assert res["verdict"] == "要修正"
    assert res["issues"][0]["severity"] == "高"


def test_eval_schema_strict():
    from app.evaluator import EVAL_SCHEMA

    assert set(EVAL_SCHEMA["required"]) == set(EVAL_SCHEMA["properties"])
    item = EVAL_SCHEMA["properties"]["issues"]["items"]
    assert set(item["required"]) == set(item["properties"]) and item["additionalProperties"] is False
