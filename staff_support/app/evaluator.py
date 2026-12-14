"""評価AI: 生成AIの回答を業務内容資料と照合し、ハルシネーション（根拠のない記述）を検出する。

生成とは別のデプロイ（既定は推論力の高い gpt-5.6-sol）を使い、生成AIと同じ思い込みを
共有しにくくする。LLM 評価の前に、機械的に確認できる項目はルールで検査する。
"""

from __future__ import annotations

import json
import re

from .azure_client import get_client
from .config import Settings

EVAL_PROMPT = """あなたは幕僚の回答を審査する評価官です。生成AIとは独立した立場で、
回答が「依頼」「地図で指定された地点」「業務内容資料」だけを根拠にしているかを厳しく確認します。

確認観点:
1. 根拠性: 資料に無い規程名・様式名・部署名・期限・数値・手順が書かれていないか（最重要）
2. 業務の対応付け: matched_gyomu が資料の業務ID・業務名と一致し、依頼に対して妥当か
3. 座標: map_features の座標が指定地点と一致するか。地名から推定した座標は description に「推定」とあるか
4. 網羅性: 資料にある重要な手順・留意事項の抜け落ちがないか
5. 確認事項: 資料で判断できない点を断定していないか
6. 地図操作: map_commands が利用者の求めた表示変更と一致し、求めていない操作をしていないか

判定:
- 合格: 根拠のない記述が無い（軽微な表現の問題のみ）
- 要修正: 根拠のない記述や重要な抜けがあるが、修正で直せる
- 不合格: 業務の取り違えなど、回答の前提が誤っている
issues には問題ごとに、該当箇所（field）・問題点・重大度・資料上の根拠（無ければ「資料に記載なし」）を書く。
grounding_score は根拠性を 0〜100 で採点する。
"""

EVAL_SCHEMA: dict = {
    "type": "object",
    "additionalProperties": False,
    "required": ["verdict", "grounding_score", "issues", "summary"],
    "properties": {
        "verdict": {"type": "string", "enum": ["合格", "要修正", "不合格"]},
        "grounding_score": {"type": "integer"},
        "issues": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["field", "problem", "severity", "evidence"],
                "properties": {
                    "field": {"type": "string"},
                    "problem": {"type": "string"},
                    "severity": {"type": "string", "enum": ["高", "中", "低"]},
                    "evidence": {"type": "string"},
                },
            },
        },
        "summary": {"type": "string"},
    },
}


def rule_check(
    answer: dict,
    retrieved_ids: set[str],
    points: list[dict],
    map_state: dict | None = None,
    basemaps: list[str] | None = None,
) -> list[dict]:
    """LLMを使わずに確認できる矛盾を検出する。"""
    issues: list[dict] = []
    known_targets = set((map_state or {}).get("features", [])) | {f.get("name") for f in answer.get("map_features", [])} | {"all"}
    for c in answer.get("map_commands", []):
        a = c.get("action")
        problem = ""
        if a == "basemap" and basemaps is not None and c.get("basemap") not in basemaps:
            problem = f"背景地図「{c.get('basemap')}」は利用できません"
        elif a == "fly_to" and not (-180 <= c.get("lon", 999) <= 180 and -90 <= c.get("lat", 999) <= 90 and c.get("height_m", 0) > 0):
            problem = "fly_to の経度・緯度・高度が不正です"
        elif a in {"style", "hide", "show"} and c.get("target") not in known_targets:
            problem = f"地図に「{c.get('target')}」という要素はありません"
        elif a == "style" and not re.fullmatch(r"#[0-9a-fA-F]{6}", c.get("color", "")):
            problem = f"色指定「{c.get('color')}」が #rrggbb 形式ではありません"
        if problem:
            issues.append({"field": "map_commands", "problem": problem, "severity": "中", "evidence": json.dumps(c, ensure_ascii=False)[:200]})
    for g in answer.get("matched_gyomu", []):
        if g.get("id") not in retrieved_ids:
            issues.append(
                {
                    "field": "matched_gyomu",
                    "problem": f"業務ID {g.get('id')} は検索された業務内容資料に存在しません",
                    "severity": "高",
                    "evidence": f"資料の業務ID: {', '.join(sorted(retrieved_ids)) or 'なし'}",
                }
            )
    for f in answer.get("map_features", []):
        coords = f.get("coordinates") or []
        need = {"point": 1, "route": 2, "area": 3}.get(f.get("kind"), 1)
        bad = [c for c in coords if len(c) < 2 or not (-180 <= c[0] <= 180 and -90 <= c[1] <= 90)]
        if bad or len(coords) < need:
            issues.append(
                {
                    "field": "map_features",
                    "problem": f"「{f.get('name')}」の座標が不正です（{f.get('kind')} には {need} 点以上の [経度, 緯度] が必要）",
                    "severity": "中",
                    "evidence": json.dumps(coords, ensure_ascii=False)[:200],
                }
            )
    if points and answer.get("map_features") == []:
        issues.append(
            {
                "field": "map_features",
                "problem": "地図で地点が指定されていますが、地図への描画がありません",
                "severity": "低",
                "evidence": f"指定地点 {len(points)} 件",
            }
        )
    return issues


def evaluate(
    settings: Settings,
    user_input: str,
    answer: dict,
    retrieved_ids: set[str],
    points: list[dict],
    map_state: dict | None = None,
    basemaps: list[str] | None = None,
) -> dict:
    issues = rule_check(answer, retrieved_ids, points, map_state, basemaps)
    if settings.llm_provider == "mock" or not settings.evaluation_enabled:
        severe = any(i["severity"] in {"高", "中"} for i in issues)
        return {
            "verdict": "要修正" if severe else "合格",
            "grounding_score": 100 if not severe else 50,
            "issues": issues,
            "summary": "ルール検査のみ（評価AIは未使用）" if not settings.evaluation_enabled or settings.llm_provider == "mock" else "",
            "evaluator": "rules",
        }

    client = get_client(settings, evaluator=True)
    kwargs: dict = {}
    if settings.eval_reasoning_effort:
        kwargs["reasoning"] = {"effort": settings.eval_reasoning_effort}
    res = client.responses.create(
        model=settings.eval_deployment,
        instructions=EVAL_PROMPT,
        input=(
            f"{user_input}\n\n## 審査対象の回答（生成AIの出力）\n"
            f"{json.dumps(answer, ensure_ascii=False, indent=1)}\n\n"
            f"## 機械検査で見つかった問題\n{json.dumps(issues, ensure_ascii=False) if issues else 'なし'}"
        ),
        text={"format": {"type": "json_schema", "name": "staff_answer_evaluation", "schema": EVAL_SCHEMA, "strict": True}},
        **kwargs,
    )
    result = json.loads(res.output_text)
    # ルール検査の重大な問題は評価AIの判定に関わらず残す
    if any(i["severity"] == "高" for i in issues) and result["verdict"] == "合格":
        result["verdict"] = "要修正"
    known = {(i["field"], i["problem"]) for i in result["issues"]}
    result["issues"] = [i for i in issues if (i["field"], i["problem"]) not in known] + result["issues"]
    result["evaluator"] = settings.eval_deployment
    return result


def feedback_text(evaluation: dict) -> str:
    lines = [f"- [{i['severity']}] {i['field']}: {i['problem']}（根拠: {i['evidence']}）" for i in evaluation["issues"]]
    return (
        "## 評価AIからの指摘（前回の回答は不採用）\n"
        f"判定: {evaluation['verdict']} / 根拠性 {evaluation['grounding_score']}点\n"
        + "\n".join(lines)
        + "\n上記を修正し、業務内容資料に根拠のある記述だけで回答し直してください。"
        "資料で判断できない点は points_to_confirm に移してください。"
    )
