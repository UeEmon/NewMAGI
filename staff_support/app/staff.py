"""幕僚支援: 依頼に対してマッチした業務内容を根拠に、対応案を生成する。"""

from __future__ import annotations

import json
import logging
import re

from .azure_client import get_client
from .config import Settings
from .documents import GyomuDoc
from .evaluator import evaluate, feedback_text
from .matcher import GyomuMatch

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """あなたは組織の指揮官・管理者を補佐する幕僚（スタッフ）です。
依頼（指示・相談・状況報告）を受け取り、提供された「業務内容」資料だけを根拠に、
どの業務として処理すべきかを判断し、具体的な対応案を日本語で簡潔に作成します。

守ること:
- 根拠は与えられた業務内容資料に限る。資料に無い規程名・期限・数値を作らない。
- 資料で判断できない点は points_to_confirm に挙げる。
- 該当する業務が資料に無い場合は matched_gyomu を空にし、その旨を situation_summary に書く。
- matched_gyomu の id は資料に記載の業務IDをそのまま使う。
- draft_report は指揮官・上長に上げる報告文（結論→理由→対応案の順、300字程度）。

地図（GIS）への描画:
- 依頼や「地図で指定された地点」に場所が含まれる場合、map_features に地図へ描く要素を入れる。
  kind は point（地点）/ area（範囲・区域）/ route（経路）。
- coordinates は [経度, 緯度] の配列（WGS84）。point は1点、route は2点以上、area は3点以上（閉じなくてよい）。
- 地図で指定された地点の座標はそのまま使う。地名だけで正確な座標が分からない場合は推定値とし、
  description に「座標は推定」と書く。場所が無い依頼では map_features を空にする。
- height_m は3D表示用の高さ（m）。area は立ち入り制限区域などを立体で示したいときに 50〜300 程度、
  不要なら 0。
- category は 対象 / 拠点 / 危険 / 経路 / その他 のいずれか。
- 依頼が会話の続きの場合は、それまでのやり取りを踏まえて答える。

地図の表示操作（map_commands）:
- 利用者が地図の見た目・視点・表示内容の変更を求めたら、map_commands に操作を順に入れる。
  求めていなければ空にする。地図操作だけの依頼なら matched_gyomu などは空でよい。
- action ごとに使う項目（使わない項目は空文字・0・false）:
  basemap: basemap に「利用できる背景地図」の名前 / fly_to: lon, lat, height_m（視点の高度m）, pitch_deg（-90で真上）, heading_deg
  view_mode: mode に 3D か 2D / clear: 描画済み要素をすべて消す / terrain・buildings: enabled で地形起伏・3D建物の表示切替
  style: target（要素名）の色を color（#rrggbb）に変える / hide・show: target（要素名、all で全部）の表示切替
- target には「現在の地図」に表示中の要素名をそのまま使う。
"""

RESPONSE_SCHEMA: dict = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "situation_summary",
        "matched_gyomu",
        "recommended_actions",
        "points_to_confirm",
        "risks",
        "draft_report",
        "map_features",
        "map_commands",
    ],
    "properties": {
        "situation_summary": {"type": "string", "description": "依頼内容の要約と判断"},
        "matched_gyomu": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "name", "reason", "confidence"],
                "properties": {
                    "id": {"type": "string"},
                    "name": {"type": "string"},
                    "reason": {"type": "string"},
                    "confidence": {"type": "string", "enum": ["高", "中", "低"]},
                },
            },
        },
        "recommended_actions": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["step", "owner", "timing"],
                "properties": {
                    "step": {"type": "string"},
                    "owner": {"type": "string", "description": "担当部署・役割"},
                    "timing": {"type": "string", "description": "実施時期の目安（資料に無ければ空文字）"},
                },
            },
        },
        "points_to_confirm": {"type": "array", "items": {"type": "string"}},
        "risks": {"type": "array", "items": {"type": "string"}},
        "draft_report": {"type": "string"},
        "map_features": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "kind", "category", "description", "coordinates", "height_m"],
                "properties": {
                    "name": {"type": "string"},
                    "kind": {"type": "string", "enum": ["point", "area", "route"]},
                    "category": {"type": "string", "enum": ["対象", "拠点", "危険", "経路", "その他"]},
                    "description": {"type": "string"},
                    "coordinates": {
                        "type": "array",
                        "description": "[経度, 緯度] の配列",
                        "items": {"type": "array", "items": {"type": "number"}},
                    },
                    "height_m": {"type": "number"},
                },
            },
        },
        "map_commands": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["action", "basemap", "lon", "lat", "height_m", "pitch_deg", "heading_deg", "mode", "enabled", "target", "color"],
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["basemap", "fly_to", "view_mode", "clear", "terrain", "buildings", "style", "hide", "show"],
                    },
                    "basemap": {"type": "string"},
                    "lon": {"type": "number"},
                    "lat": {"type": "number"},
                    "height_m": {"type": "number"},
                    "pitch_deg": {"type": "number"},
                    "heading_deg": {"type": "number"},
                    "mode": {"type": "string", "enum": ["3D", "2D", ""]},
                    "enabled": {"type": "boolean"},
                    "target": {"type": "string"},
                    "color": {"type": "string"},
                },
            },
        },
    },
}


def build_context(matches: list[GyomuMatch], docs: dict[str, GyomuDoc] | None = None) -> str:
    """マッチした業務の資料をLLMに渡す形に整える。

    業務ドキュメントは1件あたり短いので、原本が手元にあれば全文を渡す（検索で拾えなかった
    セクションの取りこぼしを防ぐ）。無ければ検索でヒットしたチャンクだけを渡す。
    """
    if not matches:
        return "（該当しそうな業務内容は見つかりませんでした）"
    docs = docs or {}
    blocks = []
    for m in matches:
        parts = [f"### 業務ID: {m.gyomu_id} / 業務名: {m.name} / 担当: {m.department} / 類似度: {m.score:.2f}"]
        doc = docs.get(m.gyomu_id)
        if doc:
            parts += [f"[{s.title}]\n{s.body}" for s in doc.sections]
        else:
            parts += [f"[{e.section}]\n{e.text}" for e in m.evidence]
        blocks.append("\n".join(parts))
    return "\n\n".join(blocks)


def build_user_input(
    request: str,
    matches: list[GyomuMatch],
    docs: dict[str, GyomuDoc] | None,
    points: list[dict],
    map_state: dict | None = None,
    basemaps: list[str] | None = None,
) -> str:
    text = f"## 依頼\n{request}\n"
    if map_state or basemaps:
        ms = map_state or {}
        text += (
            "\n## 現在の地図\n"
            f"- 背景地図: {ms.get('basemap', '')} / 表示: {ms.get('mode', '3D')}\n"
            f"- 表示中の要素: {'、'.join(ms.get('features', [])) or 'なし'}\n"
            f"- 利用できる背景地図: {'、'.join(basemaps or [])}\n"
        )
    if points:
        lines = [f"- {p.get('label') or f'地点{i + 1}'}: 経度 {p['lon']:.6f}, 緯度 {p['lat']:.6f}" for i, p in enumerate(points)]
        text += "\n## 地図で指定された地点\n" + "\n".join(lines) + "\n"
    return text + f"\n## 業務内容資料（RAG検索結果）\n{build_context(matches, docs)}"


def generate(
    settings: Settings,
    request: str,
    matches: list[GyomuMatch],
    docs: dict[str, GyomuDoc] | None = None,
    history: list[dict] | None = None,
    points: list[dict] | None = None,
    feedback: str = "",
    map_state: dict | None = None,
) -> dict:
    if settings.llm_provider == "mock":
        return _mock(request, matches, docs or {}, points or [])
    if settings.llm_provider != "azure":
        raise ValueError(f"未知の LLM_PROVIDER: {settings.llm_provider}")

    client = get_client(settings)
    kwargs: dict = {}
    if settings.reasoning_effort:
        kwargs["reasoning"] = {"effort": settings.reasoning_effort}
    res = client.responses.create(
        model=settings.chat_deployment,
        instructions=SYSTEM_PROMPT,
        input=[
            *[{"role": h["role"], "content": h["content"]} for h in (history or [])],
            {"role": "user", "content": build_user_input(request, matches, docs, points or [], map_state, settings.basemap_names)},
            *([{"role": "user", "content": feedback}] if feedback else []),
        ],
        text={
            "format": {
                "type": "json_schema",
                "name": "staff_support_response",
                "schema": RESPONSE_SCHEMA,
                "strict": True,
            }
        },
        **kwargs,
    )
    return json.loads(res.output_text)


def run_staff_support(
    settings: Settings,
    request: str,
    matches: list[GyomuMatch],
    docs: dict[str, GyomuDoc] | None = None,
    history: list[dict] | None = None,
    points: list[dict] | None = None,
    map_state: dict | None = None,
) -> dict:
    """生成AI → 評価AI のループ。評価が合格でなければ指摘を渡して再生成する。

    最大 1 + MAX_REVISIONS 回生成し、合格した回答、または根拠性スコアが最も高い回答を返す。
    """
    points = points or []
    retrieved_ids = {m.gyomu_id for m in matches}
    user_input = build_user_input(request, matches, docs, points, map_state, settings.basemap_names)
    attempts: list[dict] = []
    feedback = ""
    for _ in range(1 + max(0, settings.max_revisions)):
        answer = generate(settings, request, matches, docs, history, points, feedback=feedback, map_state=map_state)
        if settings.llm_provider == "mock":
            answer["map_commands"] = mock_map_commands(request, settings.basemap_names)
        evaluation = evaluate(settings, user_input, answer, retrieved_ids, points, map_state, settings.basemap_names)
        attempts.append({"answer": answer, "evaluation": evaluation})
        log.info("評価: %s（根拠性 %s, 指摘 %d 件）", evaluation["verdict"], evaluation["grounding_score"], len(evaluation["issues"]))
        if evaluation["verdict"] == "合格":
            break
        feedback = feedback_text(evaluation)

    best = next((a for a in reversed(attempts) if a["evaluation"]["verdict"] == "合格"), None)
    best = best or max(reversed(attempts), key=lambda a: a["evaluation"]["grounding_score"])
    return {
        "answer": best["answer"],
        "evaluation": best["evaluation"],
        "attempts": [
            {"verdict": a["evaluation"]["verdict"], "grounding_score": a["evaluation"]["grounding_score"], "issues": len(a["evaluation"]["issues"])}
            for a in attempts
        ],
    }


def _mock(request: str, matches: list[GyomuMatch], docs: dict[str, GyomuDoc], points: list[dict]) -> dict:
    """APIキー無しで画面・API・RAGの流れを確認するための応答。LLMは呼ばない。"""
    if not matches:
        return {
            "situation_summary": "【モック応答】該当する業務内容が見つかりませんでした。",
            "matched_gyomu": [],
            "recommended_actions": [],
            "points_to_confirm": ["依頼の担当業務を確認してください"],
            "risks": [],
            "draft_report": "",
            "map_features": _mock_features(points),
            "map_commands": [],
        }
    top = matches[0]
    doc = docs.get(top.gyomu_id)
    procedure = doc.section("主な手順") if doc else "\n".join(e.text for e in top.evidence if "手順" in e.section)
    steps = []
    for line in procedure.splitlines():
        line = re.sub(r"^\s*(?:[-*・]|\d+[.)．])\s*", "", line).strip()
        if line:
            steps.append({"step": line, "owner": top.department, "timing": ""})
    return {
        "situation_summary": f"【モック応答・LLM未接続】依頼は「{top.name}」に該当する可能性が高いです。",
        "matched_gyomu": [
            {"id": m.gyomu_id, "name": m.name, "reason": f"類似度 {m.score:.2f}", "confidence": "中"}
            for m in matches
        ],
        "recommended_actions": steps,
        "points_to_confirm": [],
        "risks": [],
        "draft_report": f"本件は{top.department}の「{top.name}」として処理します。",
        "map_features": _mock_features(points),
        "map_commands": [],
    }


def _mock_features(points: list[dict]) -> list[dict]:
    """地図で指定された地点をそのまま描画要素として返す（3地点以上なら範囲も描く）。"""
    feats = [
        {
            "name": p.get("label") or f"指定地点{i + 1}",
            "kind": "point",
            "category": "対象",
            "description": "地図で指定された地点（モック）",
            "coordinates": [[p["lon"], p["lat"]]],
            "height_m": 0,
        }
        for i, p in enumerate(points)
    ]
    if len(points) >= 3:
        feats.append(
            {
                "name": "指定範囲",
                "kind": "area",
                "category": "危険",
                "description": "指定地点を結んだ範囲（モック）",
                "coordinates": [[p["lon"], p["lat"]] for p in points],
                "height_m": 100,
            }
        )
    return feats


_EMPTY_CMD = {"basemap": "", "lon": 0, "lat": 0, "height_m": 0, "pitch_deg": 0, "heading_deg": 0, "mode": "", "enabled": False, "target": "", "color": ""}


def mock_map_commands(request: str, basemaps: list[str]) -> list[dict]:
    """APIキー無しでも地図操作の流れを試せるよう、決まった言い回しだけ解釈する。"""
    cmds: list[dict] = []
    for name in basemaps:
        if name in request:
            cmds.append({**_EMPTY_CMD, "action": "basemap", "basemap": name})
    if "2D" in request or "２Ｄ" in request or "平面" in request:
        cmds.append({**_EMPTY_CMD, "action": "view_mode", "mode": "2D"})
    elif "3D" in request or "３Ｄ" in request or "立体" in request:
        cmds.append({**_EMPTY_CMD, "action": "view_mode", "mode": "3D"})
    if any(w in request for w in ("消して", "消去", "クリア")):
        cmds.append({**_EMPTY_CMD, "action": "clear"})
    if "建物" in request:
        cmds.append({**_EMPTY_CMD, "action": "buildings", "enabled": "非表示" not in request})
    if "地形" in request:
        cmds.append({**_EMPTY_CMD, "action": "terrain", "enabled": "非表示" not in request})
    return cmds
