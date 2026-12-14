"""行動方針案（OOA）の多数決提案。

1. 案出し: 3つのAI（既定は gpt-5.6-sol / terra / luna、それぞれ異なる視点）が並列に行動方針案を出す
2. 投票:   全案を匿名化（A, B, C…）し、提示順を投票者ごとに入れ替えて、3つのAIが並列に全案を順位付けする
3. 集計:   ボルダ得点（1位=案数-1点 … 最下位=0点）で候補順を決め、同点は第1位票の多い順。
           3票中2票以上で1位なら「多数決1位」とする
4. 審査:   評価AIが上位案を業務内容資料と照合し、根拠のない記述を指摘する

別モデル・別視点にすることで、1つのAIの思い込みや偏りに候補順が引きずられにくくする。
"""

from __future__ import annotations

import json
import logging
import random
import string
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from .azure_client import get_client
from .config import Settings
from .documents import GyomuDoc
from .evaluator import evaluate
from .matcher import GyomuMatch
from .staff import RESPONSE_SCHEMA, build_user_input

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Panelist:
    name: str  # 表示名（AI-1 など）
    deployment: str
    perspective: str


def parse_panel(spec: str) -> list[Panelist]:
    """"デプロイ名:視点,デプロイ名:視点,..." を読む。"""
    panel = []
    for i, part in enumerate(p.strip() for p in spec.split(",") if p.strip()):
        dep, _, view = part.partition(":")
        panel.append(Panelist(f"AI-{i + 1}", dep.strip(), view.strip() or "総合"))
    if len(panel) < 2:
        raise ValueError("OOA_PANEL には2つ以上のAIを指定してください")
    return panel


_FEATURE = RESPONSE_SCHEMA["properties"]["map_features"]

PROPOSE_PROMPT = """あなたは幕僚チームの一員として、指揮官・管理者に示す行動方針案（OOA）を起案します。
あなたの重視する視点: {perspective}

守ること:
- 提供された「業務内容」資料と依頼・指定地点だけを根拠にする。資料に無い規程・期限・数値を作らない。
- 互いに実質的に異なる案を {n} 個出す（同じ案の言い換えにしない）。視点に沿った案を少なくとも1つ含める。
- steps は実行順。advantages / disadvantages / risks は具体的に、資料で判断できない点は risks に「要確認」として書く。
- gyomu_ids には根拠とした業務ID（資料記載のもの）を入れる。
- 場所が関わる場合は map_features に描画要素を入れる（[経度, 緯度]、推定座標は description に明記）。無ければ空。
"""

PROPOSAL_SCHEMA: dict = {
    "type": "object",
    "additionalProperties": False,
    "required": ["options"],
    "properties": {
        "options": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "title",
                    "concept",
                    "steps",
                    "advantages",
                    "disadvantages",
                    "risks",
                    "resources",
                    "time_estimate",
                    "gyomu_ids",
                    "map_features",
                ],
                "properties": {
                    "title": {"type": "string", "description": "案の名称（20字程度）"},
                    "concept": {"type": "string", "description": "方針の骨子（2〜3文）"},
                    "steps": {"type": "array", "items": {"type": "string"}},
                    "advantages": {"type": "array", "items": {"type": "string"}},
                    "disadvantages": {"type": "array", "items": {"type": "string"}},
                    "risks": {"type": "array", "items": {"type": "string"}},
                    "resources": {"type": "string", "description": "必要な部署・人員・物資"},
                    "time_estimate": {"type": "string", "description": "所要時間の目安（資料に無ければ空文字）"},
                    "gyomu_ids": {"type": "array", "items": {"type": "string"}},
                    "map_features": _FEATURE,
                },
            },
        }
    },
}

VOTE_PROMPT = """あなたは幕僚チームの一員として、提示された行動方針案（匿名）を比較し、推奨順に順位を付けます。
あなたの重視する視点: {perspective}
ただし視点だけでなく、依頼の目的達成・実行可能性・リスク・業務内容資料との整合を総合して判断してください。
誰が起案したかは考慮しないこと。全ての案に順位を付け、ranking には案の記号だけを推奨順に並べます。
reasons には各案について、その順位にした理由を1文で書きます。
"""

VOTE_SCHEMA: dict = {
    "type": "object",
    "additionalProperties": False,
    "required": ["ranking", "reasons"],
    "properties": {
        "ranking": {"type": "array", "items": {"type": "string"}, "description": "案の記号を推奨順に"},
        "reasons": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["label", "reason"],
                "properties": {"label": {"type": "string"}, "reason": {"type": "string"}},
            },
        },
    },
}


# ---------------------------------------------------------------- LLM 呼び出し


def _call(settings: Settings, deployment: str, instructions: str, user: str, schema: dict, name: str) -> dict:
    client = get_client(settings)
    kwargs: dict = {}
    if settings.reasoning_effort:
        kwargs["reasoning"] = {"effort": settings.reasoning_effort}
    res = client.responses.create(
        model=deployment,
        instructions=instructions,
        input=user,
        text={"format": {"type": "json_schema", "name": name, "schema": schema, "strict": True}},
        **kwargs,
    )
    return json.loads(res.output_text)


def _propose(settings: Settings, p: Panelist, user_input: str, n: int) -> list[dict]:
    if settings.llm_provider == "mock":
        return []  # 呼び出し側でまとめて作る
    out = _call(settings, p.deployment, PROPOSE_PROMPT.format(perspective=p.perspective, n=n), user_input, PROPOSAL_SCHEMA, "ooa_proposals")
    return out["options"][:n]


def _ballot_text(cands: list[dict], order: list[str]) -> str:
    by = {c["label"]: c for c in cands}
    blocks = []
    for label in order:
        c = by[label]
        blocks.append(
            f"### 案{label}: {c['title']}\n骨子: {c['concept']}\n手順: {' → '.join(c['steps'])}\n"
            f"利点: {'、'.join(c['advantages'])}\n欠点: {'、'.join(c['disadvantages'])}\n"
            f"リスク: {'、'.join(c['risks'])}\n所要: {c['resources']} / {c['time_estimate']}"
        )
    return "\n\n".join(blocks)


def _vote(settings: Settings, p: Panelist, user_input: str, cands: list[dict], seed: int) -> dict:
    labels = [c["label"] for c in cands]
    order = labels[:]
    random.Random(seed).shuffle(order)  # 提示順による偏りを抑える
    if settings.llm_provider == "mock":
        return _mock_vote(p, cands, seed)
    out = _call(
        settings,
        p.deployment,
        VOTE_PROMPT.format(perspective=p.perspective),
        f"{user_input}\n\n## 行動方針案（匿名・順不同）\n{_ballot_text(cands, order)}",
        VOTE_SCHEMA,
        "ooa_vote",
    )
    return out


def normalize_ranking(ranking: list[str], labels: list[str]) -> list[str]:
    """不正な記号・重複を除き、付け漏れた案は最下位にまとめて足す。"""
    seen: list[str] = []
    for r in ranking:
        r = r.strip().removeprefix("案")
        if r in labels and r not in seen:
            seen.append(r)
    return seen + [label for label in labels if label not in seen]


def tally(labels: list[str], ballots: dict[str, list[str]]) -> list[dict]:
    """ボルダ得点＋第1位票で集計し、候補順に並べる。"""
    n = len(labels)
    majority = len(ballots) // 2 + 1
    rows = {label: {"label": label, "borda": 0, "first_votes": 0, "ranks": {}} for label in labels}
    for voter, ranking in ballots.items():
        for i, label in enumerate(ranking):
            rows[label]["borda"] += n - 1 - i
            rows[label]["ranks"][voter] = i + 1
            if i == 0:
                rows[label]["first_votes"] += 1
    for r in rows.values():
        r["mean_rank"] = round(sum(r["ranks"].values()) / max(len(r["ranks"]), 1), 2)
        r["majority_first"] = r["first_votes"] >= majority
    ordered = sorted(rows.values(), key=lambda r: (-r["borda"], -r["first_votes"], r["mean_rank"], labels.index(r["label"])))
    for i, r in enumerate(ordered):
        r["position"] = i + 1
    return ordered


# ---------------------------------------------------------------- 本体


def run_ooa(
    settings: Settings,
    request: str,
    matches: list[GyomuMatch],
    docs: dict[str, GyomuDoc] | None = None,
    points: list[dict] | None = None,
    map_state: dict | None = None,
) -> dict:
    t0 = time.monotonic()
    panel = parse_panel(settings.ooa_panel)
    n = max(1, settings.ooa_options_per_ai)
    points = points or []
    user_input = build_user_input(request, matches, docs, points, map_state, settings.basemap_names)

    # 1. 案出し（並列）
    with ThreadPoolExecutor(max_workers=len(panel)) as ex:
        proposals = list(ex.map(lambda p: _propose(settings, p, user_input, n), panel))
    if settings.llm_provider == "mock":
        proposals = _mock_proposals(panel, matches, docs or {}, points, n)

    cands: list[dict] = []
    for p, opts in zip(panel, proposals, strict=True):
        for o in opts:
            cands.append({**o, "label": string.ascii_uppercase[len(cands)], "proposer": p.name, "perspective": p.perspective})
    if not cands:
        raise ValueError("行動方針案が生成されませんでした")
    labels = [c["label"] for c in cands]
    t1 = time.monotonic()

    # 2. 投票（並列・匿名・提示順は投票者ごとに変える）
    with ThreadPoolExecutor(max_workers=len(panel)) as ex:
        raw_votes = list(ex.map(lambda ip: _vote(settings, ip[1], user_input, cands, seed=ip[0]), enumerate(panel)))
    ballots = {p.name: normalize_ranking(v["ranking"], labels) for p, v in zip(panel, raw_votes, strict=True)}
    reasons = {p.name: {r["label"].removeprefix("案"): r["reason"] for r in v["reasons"]} for p, v in zip(panel, raw_votes, strict=True)}
    t2 = time.monotonic()

    # 3. 集計
    by_label = {c["label"]: c for c in cands}
    ranked = []
    for row in tally(labels, ballots):
        c = by_label[row["label"]]
        ranked.append(
            {
                **c,
                **{k: row[k] for k in ("position", "borda", "first_votes", "mean_rank", "majority_first")},
                "votes": [{"voter": v, "rank": row["ranks"][v], "reason": reasons[v].get(row["label"], "")} for v in ballots],
            }
        )

    # 4. 評価AIによる審査（全案の根拠性をまとめて確認）
    retrieved_ids = {m.gyomu_id for m in matches}
    answer_like = {
        "matched_gyomu": [{"id": gid} for gid in sorted({g for c in ranked for g in c["gyomu_ids"]})],
        "map_features": [f for c in ranked for f in c["map_features"]],
        "map_commands": [],
        "options": [{k: c[k] for k in ("position", "title", "concept", "steps", "advantages", "disadvantages", "risks", "resources", "time_estimate")} for c in ranked],
    }
    evaluation = evaluate(settings, user_input, answer_like, retrieved_ids, [], map_state, settings.basemap_names)
    t3 = time.monotonic()

    top = ranked[0]
    unanimous = all(b[0] == top["label"] for b in ballots.values())
    return {
        "candidates": ranked,
        "panel": [{"name": p.name, "deployment": p.deployment if settings.llm_provider == "azure" else "mock", "perspective": p.perspective} for p in panel],
        "ballots": ballots,
        "consensus": "全員一致" if unanimous else ("多数決" if top["majority_first"] else "得点順（1位票は分散）"),
        "evaluation": evaluation,
        "timing_ms": {"propose": round((t1 - t0) * 1000), "vote": round((t2 - t1) * 1000), "evaluate": round((t3 - t2) * 1000)},
    }


# ---------------------------------------------------------------- モック（APIキー無しの動作確認用）


def _mock_proposals(panel: list[Panelist], matches: list[GyomuMatch], docs: dict[str, GyomuDoc], points: list[dict], n: int) -> list[list[dict]]:
    top = matches[0] if matches else None
    doc = docs.get(top.gyomu_id) if top else None
    steps = [s.split(". ", 1)[-1] for s in (doc.section("主な手順").splitlines() if doc else []) if s.strip()] or ["状況を確認する"]
    gids = [top.gyomu_id] if top else []
    dept = top.department if top else "担当部署"
    feats = (
        [{"name": "対象地点", "kind": "point", "category": "対象", "description": "指定地点（モック）", "coordinates": [[points[0]["lon"], points[0]["lat"]]], "height_m": 0}]
        if points
        else []
    )
    templates = [
        ("規定手順の完全実施", "資料の手順をすべて順に実施する", steps, ["漏れが少ない"], ["時間がかかる"]),
        ("初動優先・段階対応", "最初の手順を即時実施し、残りは状況を見て判断する", steps[:2] + ["状況を再評価する"], ["初動が速い"], ["後続対応が遅れる恐れ"]),
        (f"{dept}へ委任し定期報告", f"{dept}に処理を委ね、節目ごとに報告を受ける", [f"{dept}へ指示する", "定期報告を受ける"], ["指揮官の負担が小さい"], ["状況把握が遅れる"]),
        ("関係部署合同で対処", "関係部署を集めて分担して並行処理する", ["関係部署を招集する"] + steps[:1], ["並行処理で速い"], ["調整の手間"]),
    ]
    out = []
    for i, _ in enumerate(panel):
        opts = []
        for j in range(n):
            t = templates[(i + j) % len(templates)]
            opts.append(
                {
                    "title": f"【モック】{t[0]}",
                    "concept": t[1],
                    "steps": t[2],
                    "advantages": t[3],
                    "disadvantages": t[4],
                    "risks": [],
                    "resources": dept,
                    "time_estimate": "",
                    "gyomu_ids": gids,
                    "map_features": feats,
                }
            )
        out.append(opts)
    return out


def _mock_vote(p: Panelist, cands: list[dict], seed: int) -> dict:
    """モック投票: 「初動優先」を好む投票者が多数になるよう決め打ちで順位付けする。"""
    prefs = ["初動優先", "規定手順", "合同", "委任"] if seed != 1 else ["規定手順", "初動優先", "委任", "合同"]

    def key(c: dict) -> tuple[int, str]:
        idx = next((i for i, w in enumerate(prefs) if w in c["title"]), len(prefs))
        return (idx, c["label"])

    ranking = [c["label"] for c in sorted(cands, key=key)]
    return {"ranking": ranking, "reasons": [{"label": c["label"], "reason": f"{p.perspective}の観点（モック）"} for c in cands]}
