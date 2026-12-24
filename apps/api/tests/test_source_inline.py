"""The source retains its Markdown; the rendered article retains its meaning."""
import pytest
from bs4 import BeautifulSoup

from visual_director.brief_compiler import apply_visual_system
from visual_director.component_catalog import VISUAL_SYSTEM_ORDER
from visual_director.foundation_media import _render_image_placeholder
from visual_director.light_edits import prepare_light_edits
from visual_director.parser import parse_markdown
from visual_director.renderer import render_preview
from visual_director.source_inline import render_inline, visible_evidence_parts
from visual_director.theme_fixture_plan import fixture_plan


def test_link_attributes_are_not_markup_or_formatting():
    url = "https://example.test/wiki/(a(b))/page?x=**value**&next=%22#fragment"
    label = '<b onclick="bad()">标记</b> & 文字'
    doc = BeautifulSoup(render_inline(f"**看[{label}]({url})**或[*轻读*](HTTP://example.test/)"), "html.parser")
    first, second = doc.select("a")
    assert doc.strong.get_text() == "看" + label and first.parent == doc.strong
    assert first.attrs == {"href": url, "target": "_blank", "rel": ["noopener", "noreferrer"],
                           "style": "color:inherit;text-decoration:underline;"}
    assert not first.find() and first.get_text() == label
    assert second["href"] == "HTTP://example.test/" and second.em.get_text() == "轻读"


@pytest.mark.parametrize("target", [
    "javascript:alert(1)", "data:text/html,123", "file:///tmp/name", "//example.test", "../dir",
    "http:", "https:///missing", "https://[bad", "https://server:65536", "https://user@server",
    'https://example.test/"onclick="bad', "http://example.test/\tfoo", "https://example.test/\x00foo",
    "https://example.test\\other", 'https://example.test/ "title"', "https://example.test/<>",
])
def test_invalid_or_unsupported_links_stay_literal(target):
    source = f"[**不激活**]({target})"
    doc = BeautifulSoup(render_inline(source), "html.parser")
    assert not doc.find() and doc.get_text() == source


def test_no_accidental_links_or_emphasis_in_literals():
    source = (r"![图](https://example.test/) \[字](https://example.test/) "
              r"`[说明](https://example.test/) **示例**` 2 * 3 * 4 3*4*5 https://example.test/a*foo*b *未闭合"
              "\n*跨行也不算\n```md\n[代码](https://example.test) **字面**\n```")
    doc = BeautifulSoup(render_inline(source), "html.parser")
    assert not doc.select("a,strong,em")
    assert doc.get_text() == source.replace("\n", "")


def test_visible_evidence_uses_the_same_boundaries_and_never_url_text():
    source = r"对照[*左*与**右**](https://example.test/private)和**表\*一\***。"
    assert visible_evidence_parts(source) == ["对照左与右和表*一*。"]


def test_plan_reason_is_not_an_author_link():
    reason = "[非正文](https://example.test/)"
    slot = {"image_slot_id": "slot-1", "purpose": "semantic_scene", "aspect_ratio": "4:3", "reason": reason}
    doc = BeautifulSoup(_render_image_placeholder(slot, {"accent": "#000"}), "html.parser")
    assert not doc.find("a") and reason in doc.get_text()


def test_emphasis_inside_an_already_bold_link_label():
    text = "[***标签***](https://example.test/)"
    link = BeautifulSoup(render_inline(text), "html.parser").a
    assert link["href"] == "https://example.test/"
    assert link.strong.em.get_text() == "标签"
    assert visible_evidence_parts(text) == ["标签"]


def test_adjacent_strong_and_literal_dimensions_survive_the_same_line():
    source = "**甲****乙** 3*4*5 **https://example.test/?x=*test*&id=1** *斜体*"
    doc = BeautifulSoup(render_inline(source), "html.parser")
    assert [tag.get_text() for tag in doc.select("strong")] == ["甲", "乙", "https://example.test/?x=*test*&id=1"]
    assert [tag.get_text() for tag in doc.select("em")] == ["斜体"]
    assert visible_evidence_parts(source) == ["甲乙 3*4*5 ", " 斜体"]


@pytest.mark.parametrize("theme", VISUAL_SYSTEM_ORDER)
def test_article_fields_render_labels_and_targets_once_without_touching_source(theme):
    source = r"""# 记录

**选** [**第一项**](https://first.example/a)**。**看*范围*和**表\*一\***。

> [第二项](http://second.example/)

- [第三项](https://third.example/path)

| 标题 | 说明 |
| --- | --- |
| [第四项](https://fourth.example/) | 字段 |

## 参考资料

- [**第五项**](https://fifth.example/full?x=a&y=b)
"""
    article = parse_markdown(source)
    plan = apply_visual_system(fixture_plan(article), theme)
    doc = BeautifulSoup(render_preview(article, plan, brand_profile={}), "html.parser")
    assert [(a.get_text(), a["href"]) for a in doc.main.select("a")] == [
        ("第一项", "https://first.example/a"), ("第二项", "http://second.example/"),
        ("第三项", "https://third.example/path"), ("第四项", "https://fourth.example/"),
        ("第五项", "https://fifth.example/full?x=a&y=b"),
    ]
    para = doc.select_one('[data-editor-block-ids="block-002"]')
    assert para.get_text() == "选 第一项。看范围和表*一*。"
    assert [node.get_text() for node in para.select("strong")] == ["选", "第一项", "。", "表*一*"]
    assert para.em.get_text() == "范围"
    assert para.select_one("a > strong")["style"] == para.strong["style"]
    assert "fifth.example" in doc.select_one('[data-content-role="reference-item"]').get_text()
    assert article.blocks[1].content == source.split("\n")[2]
    assert prepare_light_edits(article, [{"block_id": "block-002", "original": "看", "replacement": "读"}]) == ({}, [])
