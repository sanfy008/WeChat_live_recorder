"""段落筛选：漏块会让档案缺场，多收块会让模型读到无关内容。

两条都要测：该收的收（含实体名）、该丢的丢（只有排除项）。
"""

from __future__ import annotations

from wxlive.insights import blocks, registry

ENT = registry.Entity(key="华实", prefix="HS", aliases=["华实", "天河华实"],
                      exclude=["黄埔华实", "黄埔华实初"])

DIGEST = """# AI 整理要点

## 一句话概括
天河区民办，鸡娃型。

## 主要话题
- **华实定位**：720 档，排在白六之后。

## 天省费用
- 4.2 万每学期，三年约 30 万。

## 提到的学校与评价
- 黄埔华初/黄埔华实 — 同一所；分层可达 A。
- 天河华实 — 天河区全科均分第一。
"""

ONLY_EXCLUDED = """## 黄埔区
- 黄埔华实初 — 打电话问定位费。
"""


def test_split_blocks_keeps_heading_with_body():
    bs = blocks.split_blocks(DIGEST)
    heads = [b.heading for b in bs]
    assert "## 主要话题" in heads
    topic = next(b for b in bs if b.heading == "## 主要话题")
    assert "华实定位" in topic.body


def test_select_keeps_mention_blocks():
    picked = blocks.select(blocks.split_blocks(DIGEST), ENT)
    text = chr(10).join(b.text for b in picked)
    assert "720 档" in text
    assert "全科均分第一" in text


def test_select_drops_block_whose_only_mention_is_excluded():
    picked = blocks.select(blocks.split_blocks(ONLY_EXCLUDED), ENT)
    assert picked == [], "只提黄埔华实的块必须整块丢掉"


def test_select_drops_unrelated_blocks():
    picked = blocks.select(blocks.split_blocks(DIGEST), ENT)
    text = chr(10).join(b.text for b in picked)
    assert "4.2 万每学期" not in text


def test_render_scrubs_lines_that_only_mention_excluded_school():
    picked = blocks.select(blocks.split_blocks(DIGEST), ENT)
    text = blocks.render_for_prompt(picked, "s1", ENT)
    assert "黄埔华初" not in text, "只提黄埔华实的行必须被清掉"
    assert "全科均分第一" in text


def test_chunk_blocks_does_not_split_a_block():
    bs = [blocks.Block(f"## 块{i}", "x" * 300) for i in range(10)]
    groups = blocks.chunk_blocks(bs, limit=800)
    assert len(groups) > 1
    assert sum(len(g) for g in groups) == 10


def test_render_for_prompt_carries_session():
    bs = blocks.select(blocks.split_blocks(DIGEST), ENT)
    text = blocks.render_for_prompt(bs, "20261201_080219_x", ENT)
    assert text.count("[20261201_080219_x]") == len(bs)


def test_chunk_digest_for_full_empty_and_packing():
    assert blocks.chunk_digest_for_full("") == []
    assert blocks.chunk_digest_for_full("   \n\n  ") == []

    chunks = blocks.chunk_digest_for_full(DIGEST, limit=120)
    assert len(chunks) >= 2
    for idx, ch in enumerate(chunks):
        assert ch["chunk_idx"] == idx
        assert len(ch["chunk_sha"]) == 16
        assert len(ch["text"]) <= 120
        assert isinstance(ch["headings"], list) and ch["headings"]
    joined = "\n".join(ch["text"] for ch in chunks)
    assert "720 档" in joined
    assert "全科均分第一" in joined


def test_chunk_digest_for_full_splits_oversized_block_preserving_heading():
    lines = [f"- 第{i:02d}条：华实重点班均分721分，管理严格。" for i in range(30)]
    big_digest = "## 超长章节\n" + "\n".join(lines) + "\n\n## 短结尾\n- 结束。"
    chunks = blocks.chunk_digest_for_full(big_digest, limit=250)
    assert len(chunks) > 2
    for ch in chunks:
        assert len(ch["text"]) <= 250
        if "第" in ch["text"]:
            assert ch["text"].startswith("## 超长章节\n")
            assert "## 超长章节" in ch["headings"]
    assert any("## 短结尾" in ch["headings"] for ch in chunks)
    # 确认没有把某一条从中间切断
    for ch in chunks:
        for line in ch["text"].splitlines():
            if line.startswith("- 第"):
                assert line.endswith("管理严格。")
