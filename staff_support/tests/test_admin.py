import dataclasses
import io
import shutil

import openpyxl
import pytest
from fastapi.testclient import TestClient

from .conftest import ROOT

TOKEN = "test-admin-token"
H = {"X-Admin-Token": TOKEN}

NEW_DOC = """---
id: G-101
name: 車両運行管理
department: 総務課
keywords: [車両, 公用車, 運転, 配車]
---
## 概要
公用車の配車・運行記録・点検を管理する業務。

## 主な手順
1. 配車申請を受け付ける
2. 運転者と車両を割り当てる
3. 運行記録を確認する
"""


@pytest.fixture()
def admin(tmp_path):
    from app import main
    from app.config import get_settings

    data = tmp_path / "gyomu"
    shutil.copytree(ROOT / "data" / "gyomu", data)
    main.init_state(dataclasses.replace(get_settings(), gyomu_data_dir=str(data), admin_token=TOKEN))
    with TestClient(main.app) as c:
        yield c, data


def test_requires_token(admin):
    c, _ = admin
    assert c.get("/api/admin/docs").status_code == 401
    assert c.get("/api/admin/docs", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200


def test_disabled_without_token(tmp_path):
    from app import main
    from app.config import get_settings

    main.init_state(dataclasses.replace(get_settings(), admin_token=""))
    with TestClient(main.app) as c:
        assert c.get("/api/admin/docs", headers=H).status_code == 503


def test_crud_and_search(admin):
    c, data = admin
    q = {"query": "公用車の配車をお願いしたい"}
    assert c.post("/api/staff-support", json={"request": q["query"]}).json()["retrieved"][:1] != [{"gyomu_id": "G-101"}]

    # 追加 → 即座に検索対象になる
    r = c.post("/api/admin/docs", json={"markdown": NEW_DOC}, headers=H)
    assert r.status_code == 201, r.text
    assert (data / "G-101.md").exists()
    s = c.post("/api/admin/search", json=q, headers=H).json()
    assert s["matches"][0]["gyomu_id"] == "G-101" and s["matches"][0]["passed"]
    assert c.post("/api/admin/docs", json={"markdown": NEW_DOC}, headers=H).status_code == 409

    # 一覧・取得
    docs = {d["id"]: d for d in c.get("/api/admin/docs", headers=H).json()}
    assert docs["G-101"]["chunks"] == 2 and docs["G-101"]["sections"] == ["概要", "主な手順"]
    assert c.get("/api/admin/docs/G-101", headers=H).json()["markdown"] == NEW_DOC

    # 編集（元ファイルは .trash に退避、.trash は読み込まれない）
    edited = NEW_DOC.replace("3. 運行記録を確認する", "3. 運行記録を確認する\n4. 月次で走行距離を報告する")
    assert c.put("/api/admin/docs/G-101", json={"markdown": edited}, headers=H).status_code == 200
    assert list((data / ".trash").glob("G-101.*.edit.md"))
    assert c.put("/api/admin/docs/G-101", json={"markdown": edited.replace("G-101", "G-102")}, headers=H).status_code == 400

    # 削除 → 索引からも消える
    assert c.delete("/api/admin/docs/G-101", headers=H).status_code == 200
    assert not (data / "G-101.md").exists()
    s = c.post("/api/admin/search", json=q, headers=H).json()
    assert all(m["gyomu_id"] != "G-101" for m in s["matches"])
    stats = c.get("/api/admin/stats", headers=H).json()
    assert stats["not_indexed"] == [] and stats["orphan_in_index"] == []


def test_validation_errors(admin):
    c, _ = admin
    assert c.post("/api/admin/docs", json={"markdown": "見出しのみ"}, headers=H).status_code == 400
    bad_id = NEW_DOC.replace("id: G-101", "id: ../../etc")
    assert c.post("/api/admin/docs", json={"markdown": bad_id}, headers=H).status_code == 400


def test_reindex_removes_orphans(admin):
    c, data = admin
    (data / "G-008_shisetsu.md").unlink()  # 管理画面を通さずファイルを消した場合
    assert "G-008" in c.get("/api/admin/stats", headers=H).json()["orphan_in_index"]
    r = c.post("/api/admin/reindex", json={}, headers=H)
    assert r.status_code == 200 and r.json()["gyomu"] == 7
    assert c.get("/api/admin/stats", headers=H).json()["orphan_in_index"] == []


def test_convert_xlsx_with_markitdown(admin):
    c, _ = admin
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["手順", "担当"])
    ws.append(["配車申請を受け付ける", "総務課"])
    buf = io.BytesIO()
    wb.save(buf)
    r = c.post(
        "/api/admin/convert",
        files={"file": ("車両運行.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        headers=H,
    )
    assert r.status_code == 200, r.text
    assert "配車申請を受け付ける" in r.json()["markdown"]
    assert c.post("/api/admin/convert", files={"file": ("x.exe", b"MZ", "application/octet-stream")}, headers=H).status_code == 400
