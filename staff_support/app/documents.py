"""業務内容ドキュメント（Markdown + YAML front matter）の読み込みとチャンク分割。

書式:
    ---
    id: G-001
    name: 人事異動手続
    department: 人事課
    keywords: [異動, 発令]
    ---
    ## 概要
    ...
    ## 主な手順
    ...
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

_FRONT_MATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?(.*)\Z", re.S)
_HEADING = re.compile(r"^##\s+(.+?)\s*$", re.M)


@dataclass
class Section:
    title: str
    body: str


@dataclass
class GyomuDoc:
    id: str
    name: str
    department: str = ""
    keywords: list[str] = field(default_factory=list)
    sections: list[Section] = field(default_factory=list)
    source: str = ""

    def section(self, title: str) -> str:
        for s in self.sections:
            if s.title == title:
                return s.body
        return ""


@dataclass
class Chunk:
    gyomu_id: str
    gyomu_name: str
    department: str
    section: str
    text: str  # 埋め込み対象（業務名などの文脈付き）
    body: str  # 表示・LLM投入用の本文
    source: str
    index: int
    keywords: list[str] = field(default_factory=list)


def parse_doc(text: str, source: str = "") -> GyomuDoc:
    m = _FRONT_MATTER.match(text)
    if not m:
        raise ValueError(f"{source}: YAML front matter（--- で囲んだ id / name）がありません")
    meta = yaml.safe_load(m.group(1)) or {}
    body = re.sub(r"<!--.*?-->", "", m.group(2), flags=re.S)
    if not meta.get("id") or not meta.get("name"):
        raise ValueError(f"{source}: front matter に id と name が必要です")

    sections: list[Section] = []
    heads = list(_HEADING.finditer(body))
    preamble = body[: heads[0].start()].strip() if heads else body.strip()
    if preamble:
        sections.append(Section("概要", preamble))
    for i, h in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(body)
        content = body[h.end() : end].strip()
        if content:
            sections.append(Section(h.group(1), content))

    keywords = meta.get("keywords") or []
    if isinstance(keywords, str):
        keywords = [k.strip() for k in re.split(r"[,、]", keywords) if k.strip()]
    return GyomuDoc(
        id=str(meta["id"]),
        name=str(meta["name"]),
        department=str(meta.get("department", "")),
        keywords=[str(k) for k in keywords],
        sections=sections,
        source=source,
    )


def load_docs(data_dir: str | Path) -> list[GyomuDoc]:
    root = Path(data_dir)
    paths = sorted(
        p for p in root.glob("**/*.md") if not any(part.startswith(".") for part in p.relative_to(root).parts)
    )  # .trash など隠しフォルダ（管理画面の退避先）は除く
    docs = [parse_doc(p.read_text(encoding="utf-8"), source=str(p.relative_to(root))) for p in paths]
    ids = [d.id for d in docs]
    dup = {i for i in ids if ids.count(i) > 1}
    if dup:
        raise ValueError(f"業務IDが重複しています: {sorted(dup)}")
    return docs


def chunk_doc(doc: GyomuDoc, max_chars: int = 800) -> list[Chunk]:
    header = f"業務: {doc.name}（{doc.department}）"
    chunks: list[Chunk] = []

    # 業務全体を表す要約チャンク。依頼文と業務の大まかな対応付けに効く
    summary_body = doc.section("概要")
    summary = f"{header}\nキーワード: {'、'.join(doc.keywords)}\n{summary_body}".strip()
    chunks.append(
        Chunk(doc.id, doc.name, doc.department, "要約", summary, summary_body, doc.source, 0, doc.keywords)
    )

    for s in doc.sections:
        if s.title == "概要":
            continue
        for part in _split(s.body, max_chars):
            chunks.append(
                Chunk(
                    doc.id,
                    doc.name,
                    doc.department,
                    s.title,
                    f"{header}\n## {s.title}\n{part}",
                    part,
                    doc.source,
                    len(chunks),
                    doc.keywords,
                )
            )
    return chunks


def _split(text: str, max_chars: int) -> list[str]:
    if len(text) <= max_chars:
        return [text]
    parts, buf = [], ""
    for para in re.split(r"\n\s*\n", text):
        if buf and len(buf) + len(para) + 2 > max_chars:
            parts.append(buf)
            buf = ""
        while len(para) > max_chars:
            parts.append(para[:max_chars])
            para = para[max_chars:]
        buf = f"{buf}\n\n{para}" if buf else para
    if buf:
        parts.append(buf)
    return parts


ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")

