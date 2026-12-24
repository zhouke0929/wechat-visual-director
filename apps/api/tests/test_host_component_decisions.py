"""Regression cases for exact host binding; no rule-generated brief in the fixture."""
import json
from pathlib import Path

import pytest

from host_fixture import bind_brief
from visual_director.brief_errors import BriefDecisionError
from visual_director.brief_compiler import compile_editorial_brief_recommended
from visual_director.parser import parse_markdown
from visual_director.text_planner import TextPlannerRequest, adopt_host_agent_editorial_brief


def decide(markdown, choices):
    parsed = parse_markdown(markdown)
    template = Path(__file__).resolve().parents[3] / "samples/showcase/brief-01-campus-project-portfolio.json"
    raw = json.loads(template.read_text(encoding="utf-8"))
    raw.update(image_intents=[], sections=[dict(component_intent=kind, source_block_ids=refs, semantic_role=role,
        visual_priority=priority, reasoning="作者选择此处原文。") for kind, refs, role, priority in choices])
    request = TextPlannerRequest(parsed, "viewpoint_trend", 5, [], {})
    normalized = adopt_host_agent_editorial_brief(raw, request)
    return compile_editorial_brief_recommended(parsed, normalized.brief, 5)["slots"]


@pytest.mark.parametrize("kind,role", [("faq_card", "faq"), ("case_card", "case")])
def test_validate_and_compile_cannot_disagree_on_title_body_pair(kind, role):
    md = "# 服务\n\n### 散场记录\n\n九点开场。\n\n另附说明。\n\n### 如何进场？\n\n出示票据。\n\n### 如何退票？\n\n线上提交。"
    with pytest.raises(BriefDecisionError, match="紧邻") as err:
        decide(md, [(kind, ["block-002","block-003","block-005","block-006","block-007","block-008"], role, "high")])
    assert err.value.path == "sections[0].source_block_ids"
    slot, = decide(md, [(kind, ["block-005", "block-006"], role, "high")])
    assert slot["consume_block_ids"] == ["block-005", "block-006"]


def test_explicit_faq_and_contrast_without_cue_words():
    md = "# 手册\n\n### 什么是克重？\n\n克重是指每平方米纸的重量。\n\n另举一例。\n\n骑车出门不用等。\n\n地铁更快但要等车。"
    slots = decide(md, [("faq_card", ["block-002","block-003"], "faq", "medium"),
                        ("comparison_card", ["block-005","block-006"], "comparison", "high")])
    assert [s["content_bindings"] for s in slots] == [
        {"question": "block-002", "answer": "block-003"}, {"left": "block-005", "right": "block-006"}]


def test_adjacent_low_priority_does_not_silently_displace_high_priority():
    md = "# 指南\n\n此处有数据。\n\n此处有风险。"
    with pytest.raises(BriefDecisionError, match="相邻") as err:
        decide(md, [("evidence_callout", ["block-002"], "key_evidence", "low"),
                    ("warning_note", ["block-003"], "warning", "high")])
    assert err.value.path == "sections[1].source_block_ids"


def test_explicit_glossary_cannot_move_a_pair_across_an_h2():
    md = "# 纸张\n\n## 规格\n\n### 定量\n\n指单位面积的质量。\n\n## 外观\n\n### 颜色\n\n指纸张的色调。"
    with pytest.raises(BriefDecisionError, match="连续"):
        decide(md, [("concept_explainer", ["block-003", "block-004", "block-006", "block-007"], "concept", "high")])
    slots = decide(md, [("concept_explainer", ["block-003", "block-004"], "concept", "high"),
                        ("concept_explainer", ["block-006", "block-007"], "concept", "high")])
    assert [s["consume_block_ids"] for s in slots] == [["block-003", "block-004"], ["block-006", "block-007"]]


def test_same_headings_can_be_analysis_then_a_glossary():
    md = (
        "# 小剧场观察\n\n## 这个月发生了什么\n\n"
        "### 上座率\n\n上座率提高了，但剧场刚换了小厅，每晚来的观众反而少了。\n\n"
        "### 复购率\n\n复购率没有跟着涨，许多观众只在首演那晚来过。\n\n"
        "---\n\n## 统计口径\n\n"
        "### 上座率\n\n实际入场人数占开放座位数的比例。\n\n"
        "### 复购率\n\n当月购票两次及以上的人数占当月购票人数的比例。"
    )
    glossary = ["block-009", "block-010", "block-011", "block-012"]
    slot, = decide(md, [("concept_explainer", glossary, "concept", "high")])
    assert slot["consume_block_ids"] == glossary


def test_rejected_component_choice_is_not_saved_until_agent_revises_it(tmp_path):
    from fastapi.testclient import TestClient
    from visual_director.main import create_app

    with TestClient(create_app(str(tmp_path / "component-repair.db"))) as client:
        task = client.post("/api/v1/article-tasks", files={"markdown_file":
            ("travel.md", "# 通勤\n\n骑车半小时。\n\n乘地铁要等车。".encode(), "text/markdown")}).json()["task"]
        url = "/api/v1/article-tasks/" + task["id"]
        before = client.get(url).json()
        template = Path(__file__).resolve().parents[3] / "samples/showcase/brief-01-campus-project-portfolio.json"
        brief = json.loads(template.read_text(encoding="utf-8"))
        comparison = dict(source_block_ids=["block-002","block-003"], semantic_role="comparison",
                          component_intent="comparison_card", visual_priority="high", reasoning="对照两种方式。")
        plain = dict(comparison, source_block_ids=["block-003"], component_intent="plain", semantic_role="plain_narrative")
        brief.update(image_intents=[], sections=[comparison, plain])
        brief = bind_brief(client, url, brief)
        payload = {"mode": "start", "expected_task_version": task["version"], "editorial_brief": brief}
        rejected = client.post(url + "/generate-plans", json=payload)
        assert rejected.status_code == 422, rejected.text
        details = rejected.json()["error"]["details"]
        assert details["issues"][0]["path"] == "editorial_brief.sections[0].source_block_ids"
        assert details["next_action"] == "revise_editorial_brief"
        assert client.get(url).json() == before
        assert client.get(url + "/plans").json()["plans"] == []
        brief["sections"].pop()
        accepted = client.post(url + "/generate-plans", json=payload)
        assert accepted.status_code == 202, accepted.text
        plan, = client.get(url + "/plans").json()["plans"]
        slot, = plan["slots"]
        assert slot["content_bindings"] == {"left": "block-002", "right": "block-003"}
