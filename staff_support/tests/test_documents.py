import pytest

from app.documents import chunk_doc, load_docs, parse_doc

from .conftest import ROOT


def test_sample_docs_load():
    docs = load_docs(ROOT / "data" / "gyomu")
    assert len(docs) >= 8
    d = next(d for d in docs if d.id == "G-004")
    assert d.department == "情報システム課"
    assert "紛失" in d.keywords
    assert d.section("主な手順").startswith("1.")
    assert "サンプルデータ" not in d.section("概要")  # HTMLコメントは除外


def test_chunks_carry_context():
    doc = parse_doc("---\nid: X\nname: テスト業務\ndepartment: 課\n---\n## 概要\nあ\n## 手順\nい\n")
    chunks = chunk_doc(doc)
    assert [c.section for c in chunks] == ["要約", "手順"]
    assert chunks[1].text.startswith("業務: テスト業務（課）")


def test_front_matter_required():
    with pytest.raises(ValueError):
        parse_doc("## 概要\nfront matter なし")
