"""A verbatim substring is not sufficient evidence for an infographic node."""

import pytest

from test_agent_image_authority import IMAGE, slots
from visual_director.brief_errors import BriefDecisionError
from visual_director.image_intent import strip_structural_title_prefix
from visual_director.image_provider import ImageProviderError, build_provider_prompt
from visual_director.parser import parse_markdown


def proposal(item, label):
    article = parse_markdown(f"# 核对原句\n\n1. 查看通知\n2. {item}")
    return slots(article, [{**IMAGE, "anchor_block_id": "block-002", "source_block_ids": ["block-002"],
                            "display_labels": ["查看通知", label]}])[0]


@pytest.mark.parametrize("item,cut", [
    ("请勿携带宠物", "携带宠物"),
    ("免费开放仅限周末", "免费开放"),
    ("尚未开放", "开放"),
    ("展厅内禁止使用闪光灯拍照", "禁止使用闪光灯拍照"),
    ("每周二闭园，法定节假日除外。", "每周二闭园"),
    ("最晚入场时间为 16:30。", "16:30"),
    ("本月增长至80万人", "80万人"),
    ("本月增长了80万人", "本月增长了80万"),
    ("同比增长了两倍", "两倍"),
    ("退货率下降了 0.8 个百分点。", "退货率下降了 0.8"),
    ("2.5小时内完成", "5小时内完成"),
    ("净变化为 −8.2%", "8.2%"),
])
def test_shortening_a_qualified_fact_returns_the_node_to_the_host(item, cut):
    with pytest.raises(BriefDecisionError) as error:
        proposal(item, cut)
    assert error.value.path == "image_intents[0].display_labels[1]"
    image = proposal(item, item)
    assert image["visual_intent"]["fact_anchors"][1] == item
    assert image["visual_intent"]["visual_grammar"]["display_labels"][1] == item


@pytest.mark.parametrize("item,label", [
    ("先打开地图，查看路线", "打开地图"),
    ("**冲刺项**：有机会但存在明显不确定性；", "冲刺项"),
    ("请勿携带宠物。门口设有寄存柜。", "请勿携带宠物"),
    ("注意，2.5小时后出发。", "2.5小时后出发"),
    ("出行前请核对。9:30前到场。", "9:30前到场"),
    ("客流增长了 1,200 人。", "客流增长了 1,200 人"),
])
def test_safe_short_copy_stays_the_hosts_choice(item, label):
    assert proposal(item, label)["visual_intent"]["visual_grammar"]["display_labels"][1] == label


def test_guard_cannot_reassign_an_ambiguous_label_to_another_list():
    article = parse_markdown("# 提示\n\n1. 请勿携带宠物\n2. 核对时间\n\n新安排：\n\n1. 携带宠物\n2. 核对时间")
    with pytest.raises(BriefDecisionError) as err:
        slots(article, [{**IMAGE, "display_labels": ["携带宠物", "核对时间"]}])
    assert err.value.path == "image_intents[0].source_block_ids"


def test_one_repair_pass_identifies_all_bad_nodes():
    article = parse_markdown("# 提示\n\n1. 请勿携带宠物\n2. 免费开放仅限周末")
    with pytest.raises(BriefDecisionError) as err:
        slots(article, [{**IMAGE, "anchor_block_id": "block-002", "source_block_ids": ["block-002"],
                         "display_labels": ["携带宠物", "免费开放"]}])
    assert "block-002 第 1、2 项" in err.value.message


@pytest.mark.parametrize("profile", ["generic", "seedream"])
def test_legacy_bad_label_cannot_be_sent_again_but_is_not_rewritten(profile):
    image = proposal("请勿携带宠物", "请勿携带宠物")
    intent = image["visual_intent"]
    intent["intent_version"] = "image_visual_intent.v3"
    grammar = intent["visual_grammar"]
    grammar.update(text_mode="label_only", display_labels=["查看通知", "携带宠物"])
    with pytest.raises(ImageProviderError) as blocked:
        build_provider_prompt(image, infographic_title="原文图解", infographic_items=intent["fact_anchors"],
                              prompt_profile=profile)
    assert blocked.value.code == "infographic_copy_incomplete"
    assert grammar["display_labels"] == ["查看通知", "携带宠物"]


@pytest.mark.parametrize("title", ["9：30 前登记", "2：1 的配比", "2026 / 12 / 14 前", "一、二、三年级可参加"])
def test_numeric_heading_is_not_mistaken_for_a_section_number(title):
    assert strip_structural_title_prefix(title) == title
