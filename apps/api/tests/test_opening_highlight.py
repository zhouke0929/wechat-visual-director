import pytest
from bs4 import BeautifulSoup

from visual_director.component_catalog import VISUAL_SYSTEM_ORDER
from visual_director.parser import parse_markdown
from visual_director.renderer import render_preview
from visual_director.theme_fixture_plan import fixture_plan
from visual_director.brief_compiler import visual_system_configuration


def test_second_experiment_stays_in_place_in_headingless_article():
    paragraphs = [
        "我在窗台放了两杯水，想看看一夜之后哪一杯的温度会更低。",
        "第一杯紧靠窗边，另一杯放在架子上。",
        "早晨我先记录室温，再把两只温度计分别放进去。",
        "写这篇的时候，我还顺手试了一遍金属杯，发现它摸起来更凉，测出来的数字却很接近。",
        "我把三组记录并排抄在了同一页纸上。",
    ]
    article = parse_markdown("# 窗台上的水杯\n\n" + "\n\n".join(paragraphs))
    plan = fixture_plan(article)
    plan.update(visual_system="toy_storybook", configuration=visual_system_configuration("toy_storybook"), basic_roles={})
    dom = BeautifulSoup(render_preview(article, plan), "html.parser")
    assert not dom.select('[data-content-role="lead"], [data-theme-layout="lead"]')
    targets = [dom.select_one(f'[data-editor-block-ids="{b.id}"]') for b in article.blocks if b.type == "paragraph"]
    assert [t.get_text(strip=True) for t in targets] == paragraphs
    assert [t for t in dom.select('[data-editor-block-ids]') if t in targets] == targets
    # The same saved v1.1 plan (no new field) is not visually migrated on read.
    del plan["basic_roles"]
    legacy = BeautifulSoup(render_preview(article, plan), "html.parser")
    assert legacy.select_one('[data-editor-block-ids="block-005"][data-theme-layout="lead"]')


def _dom(article, roles, theme="light_reading"):
    plan = fixture_plan(article)
    plan.update(visual_system=theme, configuration=visual_system_configuration(theme), basic_roles=roles)
    return BeautifulSoup(render_preview(article, plan), "html.parser")


@pytest.mark.parametrize("text", [
    "写这篇的时候，我又回到窗边补记了一次温度，想确认第一次没有抄错数字。",
    "今天早晨我把三个大小相同的杯子依次放在同一个窗台上，逐个记下读数。",
    "为了核对结果，我找出去年这篇实验笔记，重新梳理了当时的全部记录。",
])
def test_narrative_in_opening_is_not_a_guide(text):
    assert _dom(parse_markdown("# 温度笔记\n\n" + text), {}).select_one('[data-editor-block-ids="block-002"]').name == "p"


@pytest.mark.parametrize("text,label", [
    ("本文将介绍三种常见的测温误差，并用同一组实验说明怎样避免误读结果。", "本文导读"),
    ("先看结论：窗台上两杯水的读数很接近，只凭手感并不能判断哪杯水的温度更高。", "先看结论"),
])
def test_headingless_article_can_still_open_with_an_explicit_lead(text, label):
    article = parse_markdown("# 温度笔记\n\n" + text + "\n\n写这篇的时候，我还找到了去年春天的实验记录，就把两组数据放在一起看了看。")
    dom = _dom(article, {"block-002": "lead" if label == "本文导读" else "conclusion"})
    assert dom.select_one('[data-editor-block-ids="block-002"]')["data-lead-kind"] == label
    assert dom.select_one('[data-editor-block-ids="block-003"]').name == "p"


@pytest.mark.parametrize("prefix", ["第一段。\n\n第二段。\n\n第三段。", "### 实测记录", "---"])
def test_even_strong_cues_after_the_opening_are_not_leads(prefix):
    article = parse_markdown("# 温度笔记\n\n" + prefix + "\n\n核心判断是温度变化不只和容器有关，也需要同时考虑日照的位置和时长。")
    assert not _dom(article, {}).select('[data-content-role="lead"], [data-theme-layout="lead"]')


@pytest.mark.parametrize("theme", VISUAL_SYSTEM_ORDER)
def test_unassigned_lists_do_not_change_semantics_with_context(theme):
    def rendered_list(context):
        article = parse_markdown("# 记录\n\n### " + context + "\n\n- 星期一\n- 星期二\n\n1. 甲\n2. 乙")
        return [node.get_text(" ", strip=True) for node in _dom(article, {}, theme).select('[data-editor-block-type$="_list"]')]

    baseline = rendered_list("记录")
    assert len(baseline) == 2
    assert baseline == rendered_list("与案例无关") == rendered_list("建议：这不是待办事项")
    for text in baseline:
        assert all(label not in text for label in ("行动清单", "案例差异", "要点拆解", "编号观点", "观点索引"))


@pytest.mark.parametrize("role,label", [("key_points", "要点拆解"), ("action_checklist", "行动清单"), ("case_points", "案例差异")])
def test_assigned_ordinary_list_roles_remain_available(role, label):
    a = parse_markdown("# 记录\n\n- 甲\n- 乙")
    node = _dom(a, {"block-002": role}, "cinematic_story").select_one('[data-editor-block-ids="block-002"]')
    assert label in node.get_text()


def test_input_semantic_symbols_and_link_targets_survive_preflight_and_render():
    from visual_director.preflight import run_preflight

    md = "# 确认单\n\n✅ 可以发出\n❌ 可以发出\n\n## 请选择入口\n\n- [报名](https://example.org/enroll)\n- [取消](https://example.org/cancel)\n\n普通正文。"
    current = run_preflight(md).parsed
    legacy = run_preflight(md, legacy_semantics=True).parsed
    assert [b.id for b in current.blocks] == [b.id for b in legacy.blocks]
    assert current.blocks[1].content == ["✅ 可以发出", "❌ 可以发出"]
    assert legacy.blocks[1].content == ["可以发出", "可以发出"]
    assert current.blocks[3].type == "unordered_list" and legacy.blocks[3].type == "reference_list"
    for theme in ("structured_grid","cinematic_story","toy_storybook"):
        dom = _dom(current, {}, theme)
        assert all(text in dom.select_one('[data-editor-block-ids="block-002"]').get_text() for text in current.blocks[1].content)
        links = dom.select('[data-editor-block-ids="block-004"] a')
        assert [(a.get_text(), a["href"]) for a in links] == [
            ("报名", "https://example.org/enroll"), ("取消", "https://example.org/cancel")
        ]
