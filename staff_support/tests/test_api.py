import pytest


def test_health_after_auto_ingest(client):
    h = client.get("/health").json()
    assert h["status"] == "ok"
    assert h["chunks"] > 0
    assert h["embedder"].startswith("local-ngram")


@pytest.mark.parametrize(
    "query,expected",
    [
        ("職員が業務用のUSBメモリを紛失したと報告があった", "G-004"),
        ("新聞記者から取材の申し込みがあった。どう回答するか", "G-005"),
        ("来月着任する職員の引継ぎと辞令の準備をしたい", "G-001"),
        ("会議室の空調が故障して動かない", "G-008"),
        ("ノートパソコンを10台購入したい。見積はどうするか", "G-002"),
    ],
)
def test_match_top1(client, query, expected):
    r = client.post("/api/match", json={"query": query, "top_k": 3})
    assert r.status_code == 200
    matches = r.json()["matches"]
    assert matches, r.json()
    assert matches[0]["gyomu_id"] == expected


def test_staff_support_mock(client):
    r = client.post("/api/staff-support", json={"request": "USBメモリを紛失したとの報告があった"})
    assert r.status_code == 200
    body = r.json()
    a = body["answer"]
    assert body["model"] == "mock"
    assert a["matched_gyomu"][0]["id"] == "G-004"
    assert len(a["recommended_actions"]) >= 3
    for key in ("situation_summary", "points_to_confirm", "risks", "draft_report"):
        assert key in a


def test_gyomu_list(client):
    ids = [g["id"] for g in client.get("/api/gyomu").json()]
    assert "G-001" in ids


def test_public_ingest_removed(client):
    # 再索引は管理API（要トークン）からのみ
    assert client.post("/api/ingest", json={"recreate": True}).status_code in (404, 405)


def test_validation(client):
    assert client.post("/api/staff-support", json={"request": ""}).status_code == 422


def test_points_become_map_features(client):
    pts = [{"lon": 139.70, "lat": 35.68}, {"lon": 139.72, "lat": 35.68}, {"lon": 139.71, "lat": 35.70}]
    r = client.post(
        "/api/staff-support",
        json={"request": "この範囲の施設で停電が発生。空調も故障", "points": pts},
    )
    assert r.status_code == 200
    feats = r.json()["answer"]["map_features"]
    assert [f["kind"] for f in feats] == ["point", "point", "point", "area"]
    assert feats[0]["coordinates"] == [[139.70, 35.68]]


def test_history_followup_keeps_gyomu(client):
    history = [
        {"role": "user", "content": "職員が業務用のUSBメモリを紛失したと報告があった"},
        {"role": "assistant", "content": "{\"situation_summary\": \"情報セキュリティ事案\"}"},
    ]
    r = client.post("/api/staff-support", json={"request": "次に何をすればいい？", "history": history})
    assert r.status_code == 200
    assert r.json()["retrieved"][0]["gyomu_id"] == "G-004"


def test_invalid_point_rejected(client):
    r = client.post("/api/staff-support", json={"request": "x", "points": [{"lon": 200, "lat": 0}]})
    assert r.status_code == 422


def test_map_config(client):
    cfg = client.get("/api/config").json()
    names = [b["name"] for b in cfg["basemaps"]]
    assert names == ["標準地図", "淡色地図", "航空写真", "オフライン"]
    assert cfg["default_basemap"] == "標準地図"
    assert cfg["home"]["lat"] == pytest.approx(35.6812)


def test_ui_served(client):
    html = client.get("/").text
    assert "/cesium/Cesium.js" in html and "/static/app.js" in html


def test_staff_support_has_evaluation(client):
    body = client.post("/api/staff-support", json={"request": "USBメモリを紛失した"}).json()
    assert body["evaluation"]["verdict"] == "合格"
    assert body["eval_model"] == "rules"
    assert len(body["attempts"]) == 1


def test_prompt_changes_map(client):
    """プロンプトだけで背景地図・2D/3D・描画消去を指示できる（mock は定型句を解釈）。"""
    r = client.post(
        "/api/staff-support",
        json={
            "request": "航空写真にして2Dで表示、前の描画は消して",
            "map_state": {"basemap": "標準地図", "mode": "3D", "features": ["指定範囲"]},
        },
    )
    assert r.status_code == 200
    cmds = r.json()["answer"]["map_commands"]
    assert [c["action"] for c in cmds] == ["basemap", "view_mode", "clear"]
    assert cmds[0]["basemap"] == "航空写真" and cmds[1]["mode"] == "2D"


def test_rule_check_map_commands():
    from app.evaluator import rule_check

    base = {"basemap": "", "lon": 0, "lat": 0, "height_m": 0, "pitch_deg": 0, "heading_deg": 0, "mode": "", "enabled": False, "target": "", "color": ""}
    answer = {
        "matched_gyomu": [],
        "map_features": [],
        "map_commands": [
            {**base, "action": "basemap", "basemap": "衛星3D"},
            {**base, "action": "fly_to", "lon": 139.7, "lat": 95, "height_m": 1000},
            {**base, "action": "style", "target": "存在しない区域", "color": "#ff0000"},
            {**base, "action": "style", "target": "指定範囲", "color": "red"},
            {**base, "action": "hide", "target": "指定範囲"},
        ],
    }
    issues = rule_check(answer, set(), [], {"features": ["指定範囲"]}, ["標準地図", "航空写真"])
    assert len(issues) == 4  # 最後の hide は正しい
