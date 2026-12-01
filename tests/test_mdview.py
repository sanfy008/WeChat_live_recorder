"""产物 md 的「AI 要点 / 逐字稿」拆分与重排。

这些用例守的是三件在真实数据上踩过的事：

1. **旧产物不迁移也要读得对** —— 磁盘上已有的 24 份是「总结在文末」布局，
   改动不能要求重跑任何一场。
2. **重排必须可重入** —— 旧写入端用 `+=` 追加，跑两次就有两份总结。
3. **没有总结时不能凭空造标题** —— 空字符串必须原样返回，
   `compose_md` 也不能给空正文加 `# AI 整理要点`。
"""

from __future__ import annotations

from wxlive import mdview

BODY = """# 微信直播逐字稿（测试）

- 会话 ID：`x`
- 时长：00:10:00

---

**[00:00-00:05]** 有家长问白省的分层怎么样。
"""

DIGEST_BODY = """## 一句话概括
本场讲白省分层。

## 主要话题
- **分层**
  - 白省按成绩分三层。
"""


def test_compose_puts_digest_first_and_adds_heading():
    md = mdview.compose_md(BODY, DIGEST_BODY)
    assert md.startswith("# AI 整理要点")
    # 总结必须在逐字稿之前
    assert md.index("# AI 整理要点") < md.index("# 微信直播逐字稿")


def test_compose_is_idempotent_on_heading():
    """build_digest 不带大标题；但已经带了也不能重复加。"""
    already = "# AI 整理要点\n\n" + DIGEST_BODY
    md = mdview.compose_md(BODY, already)
    assert md.count("# AI 整理要点") == 1


def test_split_handles_new_layout():
    md = mdview.compose_md(BODY, DIGEST_BODY)
    body, digest = mdview.split_md(md)
    assert body.startswith("# 微信直播逐字稿")
    assert digest.startswith("# AI 整理要点")
    assert "白省按成绩分三层" in digest
    assert "白省按成绩分三层" not in body
    # 分隔线不能被某一侧渲染成悬空横线
    assert not body.rstrip().endswith("---")
    assert not digest.rstrip().endswith("---")


def test_split_handles_legacy_tail_layout():
    """历史产物：总结追加在文末。不迁移文件也必须拆得对。"""
    legacy = BODY.rstrip() + "\n\n---\n\n# AI 整理要点\n\n" + DIGEST_BODY
    body, digest = mdview.split_md(legacy)
    assert "白省按成绩分三层" not in body
    assert "白省按成绩分三层" in digest
    assert "有家长问白省的分层" in body


def test_split_without_digest_returns_whole_text():
    body, digest = mdview.split_md(BODY)
    assert digest == ""
    assert body.strip() == BODY.strip()


def test_split_empty_input():
    assert mdview.split_md("") == ("", "")
    assert mdview.split_md(None) == ("", "")


def test_compose_without_digest_adds_no_heading():
    md = mdview.compose_md(BODY, "")
    assert "# AI 整理要点" not in md
    assert mdview.has_digest(md) is False


def test_recompose_split_is_stable():
    """重排版跑两次不能长出两份总结。"""
    once = mdview.compose_md(BODY, DIGEST_BODY)
    body, digest = mdview.split_md(once)
    twice = mdview.compose_md(body, digest)
    assert twice.count("# AI 整理要点") == 1
    assert mdview.split_md(twice)[1].strip() == mdview.split_md(once)[1].strip()


def test_digest_sections_strips_instruction_parenthetical():
    """标题里的括号是写给模型的指令，不该出现在目录里。"""
    secs = mdview.digest_sections(
        "## 一句话概括\nx\n## 主要话题（每个话题列出讨论的具体内容）\ny\n### 子项\nz\n"
    )
    titles = [s["title"] for s in secs]
    assert titles == ["一句话概括", "主要话题", "子项"]
    assert [s["level"] for s in secs] == [2, 2, 3]


def test_digest_stats():
    md = mdview.compose_md(BODY, DIGEST_BODY)
    st = mdview.digest_stats(md)
    assert st["has_digest"] is True
    assert st["digest_chars"] > 0
    assert st["body_chars"] > 0
