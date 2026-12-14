import dataclasses
import json
import os
import stat

import httpx
import pytest
from fastapi.testclient import TestClient
from openai import OpenAI

TOKEN = "t"
H = {"X-Admin-Token": TOKEN}


@pytest.fixture()
def admin(tmp_path, monkeypatch):
    from app import main
    from app.config import get_settings

    f = tmp_path / "config" / "ai_settings.json"
    monkeypatch.setenv("AI_SETTINGS_FILE", str(f))
    main.init_state(dataclasses.replace(get_settings(), admin_token=TOKEN))
    with TestClient(main.app) as c:
        yield c, f


def test_get_hides_secrets(admin):
    c, _ = admin
    v = c.get("/api/admin/ai-settings", headers=H).json()
    assert v["values"]["azure_openai_api_key"] == {"set": False, "hint": ""}
    assert v["values"]["llm_provider"] == "mock"
    assert "chat_deployment" in v["fields"]


def test_save_applies_without_restart_and_persists(admin):
    from app import main

    c, f = admin
    r = c.put(
        "/api/admin/ai-settings",
        json={"changes": {"chat_deployment": "gpt-5.6-sol", "azure_openai_api_key": "sk-secret-123456", "max_revisions": 2,
                          "azure_openai_base_url": "https://res.openai.azure.com/openai/v1"}},
        headers=H,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["values"]["chat_deployment"] == "gpt-5.6-sol"
    assert body["values"]["azure_openai_api_key"] == {"set": True, "hint": "…3456"}
    assert body["values"]["azure_openai_base_url"].endswith("/v1/")
    assert "sk-secret-123456" not in r.text
    assert main.state.settings.chat_deployment == "gpt-5.6-sol"  # 即時反映
    assert json.loads(f.read_text())["max_revisions"] == 2
    assert stat.S_IMODE(os.stat(f).st_mode) == 0o600

    # 再起動しても設定ファイルの値が使われる
    main.init_state(dataclasses.replace(main.state.base_settings))
    assert main.state.settings.chat_deployment == "gpt-5.6-sol"

    # .env の値に戻す
    r = c.put("/api/admin/ai-settings", json={"reset": ["chat_deployment"]}, headers=H)
    assert r.json()["values"]["chat_deployment"] == "gpt-5.6-terra"
    assert "chat_deployment" not in r.json()["overridden"]


def test_embedding_change_flags_reindex(admin):
    c, _ = admin
    r = c.put("/api/admin/ai-settings", json={"changes": {"llm_provider": "mock"}}, headers=H)
    assert r.json()["needs_reindex"] is False
    r = c.put("/api/admin/ai-settings", json={"changes": {"embedding_provider": "azure"}}, headers=H)
    assert r.json()["needs_reindex"] is True


@pytest.mark.parametrize(
    "changes",
    [
        {"llm_provider": "openai"},
        {"max_revisions": 9},
        {"azure_openai_base_url": "http://insecure"},
        {"ooa_panel": "only-one"},
        {"admin_token": "x"},
        {"evaluation_enabled": "yes"},
    ],
)
def test_validation(admin, changes):
    c, f = admin
    assert c.put("/api/admin/ai-settings", json={"changes": changes}, headers=H).status_code == 400
    assert not f.exists()


def test_requires_admin(admin):
    c, _ = admin
    assert c.get("/api/admin/ai-settings").status_code == 401


def test_connection_test_mock(admin):
    c, _ = admin
    r = c.post("/api/admin/ai-settings/test", json={}, headers=H).json()
    assert r["results"][0]["ok"]


def test_connection_test_azure(admin, monkeypatch):
    from app import azure_client

    seen = []

    def handler(request):
        body = json.loads(request.content)
        seen.append(body["model"])
        if request.url.path.endswith("/embeddings"):
            return httpx.Response(200, json={"object": "list", "data": [{"object": "embedding", "index": 0, "embedding": [0.0] * 3072}],
                                             "model": body["model"], "usage": {"prompt_tokens": 1, "total_tokens": 1}})
        if body["model"] == "gpt-5.6-luna":
            return httpx.Response(404, json={"error": {"message": "deployment not found", "code": "DeploymentNotFound"}})
        return httpx.Response(200, json={
            "id": "r", "object": "response", "created_at": 0, "model": body["model"], "status": "completed",
            "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
            "output": [{"type": "message", "id": "m", "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "text": "OK", "annotations": []}]}]})

    monkeypatch.setattr(azure_client, "_client", lambda base_url, api_key: OpenAI(
        base_url=base_url, api_key=api_key, max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(handler))))
    c, f = admin
    r = c.post(
        "/api/admin/ai-settings/test",
        json={"changes": {"llm_provider": "azure", "embedding_provider": "azure",
                          "azure_openai_base_url": "https://res.openai.azure.com/openai/v1/", "azure_openai_api_key": "k"}},
        headers=H,
    ).json()["results"]
    by = {x["target"]: x for x in r}
    assert by["生成AI"]["ok"] and by["評価AI"]["ok"] and by["埋め込み"]["detail"] == "3072 次元"
    luna = next(x for x in r if x["deployment"] == "gpt-5.6-luna")
    assert not luna["ok"] and "NotFound" in luna["detail"]
    assert not f.exists()  # テストでは保存しない
