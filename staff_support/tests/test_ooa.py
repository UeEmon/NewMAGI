import json

import httpx
from openai import OpenAI

from app import azure_client
from app.config import Settings
from app.matcher import GyomuMatch
from app.ooa import normalize_ranking, parse_panel, run_ooa, tally


def test_tally_borda_and_majority():
    labels = ["A", "B", "C"]
    ballots = {"AI-1": ["B", "A", "C"], "AI-2": ["B", "C", "A"], "AI-3": ["A", "B", "C"]}
    rows = tally(labels, ballots)
    assert [r["label"] for r in rows] == ["B", "A", "C"]
    b = rows[0]
    assert b["borda"] == 2 + 2 + 1 and b["first_votes"] == 2 and b["majority_first"]
    assert rows[1]["first_votes"] == 1 and not rows[1]["majority_first"]


def test_tally_tiebreak_first_votes():
    # A と B は同点（3点）だが、1位票の多い A が上
    rows = tally(["A", "B", "C"], {"x": ["A", "C", "B"], "y": ["B", "A", "C"], "z": ["A", "B", "C"]})
    assert rows[0]["label"] == "A"


def test_normalize_ranking():
    assert normalize_ranking(["案B", "B", "Z", "A"], ["A", "B", "C"]) == ["B", "A", "C"]


def test_parse_panel():
    p = parse_panel("gpt-5.6-sol:安全, gpt-5.6-luna")
    assert [(x.name, x.deployment, x.perspective) for x in p] == [("AI-1", "gpt-5.6-sol", "安全"), ("AI-2", "gpt-5.6-luna", "総合")]


def test_ooa_api_mock(client):
    r = client.post("/api/ooa", json={"request": "USBメモリを紛失したとの報告があった"})
    assert r.status_code == 200, r.text
    body = r.json()
    cands = body["candidates"]
    assert len(cands) == 6  # 3 AI × 2 案
    assert [c["position"] for c in cands] == list(range(1, 7))
    assert all(len(c["votes"]) == 3 for c in cands)
    assert cands[0]["borda"] >= cands[-1]["borda"]
    assert "初動優先" in cands[0]["title"] and cands[0]["majority_first"]
    assert body["consensus"] == "多数決"
    assert body["evaluation"]["verdict"] == "合格"
    assert len(body["panel"]) == 3


def _resp(model, payload):
    return httpx.Response(
        200,
        json={
            "id": "r", "object": "response", "created_at": 0, "model": model, "status": "completed",
            "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
            "output": [{"type": "message", "id": "m", "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "text": json.dumps(payload, ensure_ascii=False), "annotations": []}]}],
        },
    )


def _opt(title):
    return {"title": title, "concept": "c", "steps": ["s"], "advantages": [], "disadvantages": [], "risks": [],
            "resources": "", "time_estimate": "", "gyomu_ids": ["G-004"], "map_features": []}


def test_ooa_azure_parallel_and_anonymous(monkeypatch):
    """3デプロイに案出し→投票が届き、投票者には起案者が伏せられ、提示順が投票者ごとに違う。"""
    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        name = body["text"]["format"]["name"]
        if name == "ooa_proposals":
            return _resp(body["model"], {"options": [_opt(f"{body['model']}案1"), _opt(f"{body['model']}案2")]})
        if name == "ooa_vote":
            # 全員が B を1位、sol だけ A を1位
            ranking = ["A", "B", "C", "D", "E", "F"] if body["model"] == "gpt-5.6-sol" else ["B", "A", "C", "D", "E", "F"]
            return _resp(body["model"], {"ranking": ranking, "reasons": [{"label": "B", "reason": "速い"}]})
        return _resp(body["model"], {"verdict": "合格", "grounding_score": 90, "issues": [], "summary": ""})

    monkeypatch.setattr(
        azure_client, "_client",
        lambda base_url, api_key: OpenAI(base_url=base_url, api_key=api_key, http_client=httpx.Client(transport=httpx.MockTransport(handler))),
    )
    s = Settings(llm_provider="azure", azure_openai_base_url="https://x.openai.azure.com/openai/v1", azure_openai_api_key="k")
    out = run_ooa(s, "USB紛失", [GyomuMatch("G-004", "情報セキュリティ事案対応", "情報システム課", 0.5)])

    proposes = [c for c in calls if c["text"]["format"]["name"] == "ooa_proposals"]
    votes = [c for c in calls if c["text"]["format"]["name"] == "ooa_vote"]
    assert sorted(c["model"] for c in proposes) == ["gpt-5.6-luna", "gpt-5.6-sol", "gpt-5.6-terra"]
    assert sorted(c["model"] for c in votes) == ["gpt-5.6-luna", "gpt-5.6-sol", "gpt-5.6-terra"]
    assert all("確実性・安全重視" in c["instructions"] for c in proposes if c["model"] == "gpt-5.6-sol")
    # 匿名化: 投票の入力に起案者（AI-1 等）や視点が出ない
    assert all("AI-1" not in c["input"] and "迅速性重視" not in c["input"] for c in votes)
    # 提示順が投票者ごとに入れ替わっている
    orders = {tuple(line.split(":")[0] for line in c["input"].split("### ")[1:]) for c in votes}
    assert len(orders) > 1
    top = out["candidates"][0]
    assert top["label"] == "B" and top["first_votes"] == 2 and top["majority_first"]
    assert out["consensus"] == "多数決"
    assert [v["voter"] for v in top["votes"]] == ["AI-1", "AI-2", "AI-3"]
