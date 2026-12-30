"""Independent manuscripts only. No workbench, files or Agent required."""
import json
from itertools import permutations

import pytest

from visual_director.light_edits import (
    MAX_LIGHT_EDIT_CHARS,
    MAX_LIGHT_EDITS,
    prepare_light_edits,
    reconcile_manual,
    restore_light_edits,
)
from visual_director.parser import parse_markdown


def edit(old, new, block="block-002"):
    return {"block_id": block, "original": old, "replacement": new}


def prepare(body, *edits):
    return prepare_light_edits(parse_markdown("# 题目\n\n" + body), list(edits))


def test_study_room_example_keeps_number_and_original_source():
    old = "至于这 5 个人里面，到底有几个人是因为能晚一点走才来的，这个事儿我是真不知道。"
    new = "这 5 个人里，到底有几个是因为能晚一点走才来的？我是真不知道。"
    prefix = "我只能说，在我数的那两个时刻，后一次多了 5 个人。"
    article = parse_markdown("# 熄灯前\n\n" + prefix + old)
    changed, records = prepare_light_edits(article, [edit(old, new)])
    assert article.blocks[1].content == prefix + old
    assert changed == {"block-002": prefix + new}
    assert len(records) == 1 and records[0]["status"] == "active"
    restored, updated = restore_light_edits(json.loads(json.dumps(records)), changed, [records[0]["id"]])
    assert restored == {"block-002": prefix + old}
    assert updated[0]["status"] == "restored"
    assert records[0]["status"] == "active"


@pytest.mark.parametrize("body", [
    "## 原句", "来源：原句", "> 原句", "- 原句", "1. 原句", "3. 原句", "原句\n换行",
    "| 原句 | 另列 |\n| --- | --- |", "![原句](photo.png)", "前面![原句](photo.png)",
    "```\n原句\n```", "~~~\n原句\n~~~", "`原句`", "[原句](url)", "原句 https://site.example",
    "**原句**", "他说：“原句。”", '他说："原句。"', "「原句」", "《原句》", "图注：原句",
    "图一：原句", "图 1. 原句", "图片：原句", "图注｜原句", "本文来源：原句", "参考文献：原句",
])
def test_not_ordinary_prose(body):
    assert prepare(body, edit("原句", "新句")) == ({}, [])


def test_plain_prose_next_to_image_and_emoji_sequences_still_allowed():
    changes, _ = prepare("![照片](photo.png)\n\n图片里的动作是点赞。", edit("点赞", "👍🏽和👩‍💻", "block-003"))
    assert changes == {"block-003": "图片里的动作是👍🏽和👩‍💻。"}


@pytest.mark.parametrize("new", ["\u200b", "\u200d\ufe0f", "\u2060", "\u202e正文", "正文\u2066", "\u061c正文"])
def test_invisible_or_bidi_override_cannot_replace_visible_words(new):
    assert prepare("这是正文。", edit("正文", new)) == ({}, [])


@pytest.mark.parametrize(("old", "new"), [
    ("5 个人", "6 个人"), ("个人", "小时"), ("1.2%", "1.2‰"), ("10 km", "10 kg"),
    ("三分钟", "三小时"), ("20:50", "20:05"), ("-3℃", "3℃"), ("5 万元", "5 美元"),
    ("一个小时", "一个月"), ("两周", "两份"), ("4 个百分点", "4 个百分比"),
    ("原句", "## 小节"), ("原句", "- 清单"), ("原句", "图注：截图"), ("原句", "来源：引文"),
    ("原句", "插入\n换行"), ("原句", "换\u2028行"), ("原句", "<img>"), ("原句", "![图](path)"),
    ("原句", "**加粗**"), ("原句", "“引语”"), ("原句", "🟥 列表"), ("原句", "----"),
])
def test_protect_whole_paragraph_even_when_suggestion_omits_the_number(old, new):
    body = "5 个人在等。" if old == "个人" else old
    assert prepare(body, edit(old, new)) == ({}, [])


def test_punctuation_change_cannot_erase_a_sentence():
    assert prepare("还没有定。", edit("还没有定。", "……")) == ({}, [])
    assert prepare("到了吗。", edit("。", "？"))[0] == {"block-002": "到了吗？"}


@pytest.mark.parametrize(("body", "old", "new"), [
    ("每人仅限一张。", "一张", "多张"), ("每人只限一次。", "一次", "多次"),
    ("剩下一张照片。", "一张", "几张"), ("共买一件。", "一件", "多件"),
    ("等半小时。", "半小时", "很久"), ("半个月后再来。", "月", "年"),
    ("每天不得超过三百毫升。", "毫升", "毫克"), ("用了 300 毫克。", "毫克", "毫升"),
    ("面积三平方米。", "平方米", "平方公里"), ("平均每秒 5 米/秒。", "米/秒", "米/分"),
    ("三升/人。", "升/人", "升/天"), ("不超过5人。", "不超过", "超过"),
    ("每人仅限 5 次。", "每人仅限", "每人"), ("不得超过三百毫升。", "不得超过", "超过"),
    ("应不少于 8 份。", "不少于", "少于"), ("低于三成。", "低于", "高于"),
    ("五天以内。", "以内", "以外"), ("3 人以上。", "以上", "以下"),
    ("步行 3 公里。", "公里", "英里"), ("步行 3公里。", "公里", "英里"),
    ("路程一公里。", "一公里", "不远"), ("限速 5 公里/小时。", "小时", "分钟"),
    ("升高 3 摄氏度。", "摄氏度", "华氏度"), ("气温升高一度。", "升高一度", "升高"),
    ("气温升高一摄氏度。", "摄氏度", "华氏度"), ("气温升高一度左右。", "左右", "以上"),
    ("容量 5\u3000纳升。", "纳升", "皮升"), ("样本为 8  微摩尔。", "微摩尔", "纳摩尔"),
    ("距离 3\u00a0英尺。", "英尺", "英寸"),
])
def test_quantities_protect_units_and_adjacent_limits_across_edit_boundaries(body, old, new):
    assert prepare(body, edit(old, new)) == ({}, [])


@pytest.mark.parametrize(("old", "new"), [
    ("我拿出一个事先准备好的袋子，把照片全都放在一起。", "我拿出袋子，把照片放好。"),
    ("如果顺利的话，半小时就能做完。", "顺利的话，半小时就能做完。"),
    ("按要求来说，每人只限一次。", "按要求，每人只限一次。"),
    ("把大家来挑的照片放在同一个文件夹里，放在一起。", "把要挑的照片放进同一个文件夹。"),
    ("我和朋友一起走了 3 公里才走到那里。", "我和朋友走了 3 公里才到。"),
    ("气温又再次升高一度。", "气温又升高一度。"),
])
def test_trimming_filler_around_unchanged_quantities_is_allowed(old, new):
    assert prepare(old, edit(old, new))[0] == {"block-002": new}


def test_malformed_missing_repeated_overlapping_or_chained_edits_do_not_block_good_ones():
    body = "重复。重复。哈哈哈。我觉得有点慢。后来走了。"
    article = parse_markdown("# 题目\n\n" + body)
    for bad in (None, "not a list", {}, 3):
        assert prepare_light_edits(article, bad) == ({}, [])
    changes, records = prepare_light_edits(article, [
        None, 123, "bad", [], {}, edit([], "替代"), edit("我觉得", {}), edit("我觉得", "替代", []),
        edit("题目", "标题", "block-001"), edit("我觉得", "替代", "block-999"),
        edit("重复。", "替代"), edit("哈哈", "替代"), edit("我觉得", ""), edit("我觉得", "  "),
        edit("我觉得", "我觉得"), edit("我觉得", "重复。"), edit("我觉得", "字" * (MAX_LIGHT_EDIT_CHARS + 1)),
        edit("我觉得有点慢。", "有点慢。"), edit("有点慢。", "慢。"), edit("我觉得有点慢。", "再改。"),
        edit("后来走了。", "有点慢。"), edit("后来走了。", "就走了。"),
    ])
    assert changes == {"block-002": "重复。重复。哈哈哈。有点慢。就走了。"}
    assert len(records) == 2


def test_edit_budget_and_paragraph_length():
    edits = [edit("原句", "新句", f"block-{n + 2:03}") for n in range(MAX_LIGHT_EDITS + 2)]
    assert len(prepare("\n\n".join(["原句"] * len(edits)), *edits)[1]) == MAX_LIGHT_EDITS
    assert prepare("字" * 5998 + "原句", edit("原句", "更长了")) == ({}, [])
    too_long = "字" * (MAX_LIGHT_EDIT_CHARS + 1)
    assert prepare(too_long, edit(too_long, "更短")) == ({}, [])


def test_proof_sheet_example_can_trim_indefinite_classifier_but_not_measurements():
    old = ("接下来要做的一件事情，就是把刚刚排好的这张校对纸交给一个先前没有参与过这次排版的人，"
           "请这个人随便指一张，再让这个人按纸上的号去文件夹里找出对应的那张照片来。")
    new = ("接下来，把排好的校对纸交给一个没参与过这次排版的人。"
           "请他随便指一张，再让他按纸上的号去文件夹里找出对应的照片。")
    assert prepare(old, edit(old, new))[0] == {"block-002": new}
    assert prepare("用了一个小时。", edit("一个小时", "两个小时")) == ({}, [])
    assert prepare("用时一小时。", edit("一小时", "一分钟")) == ({}, [])


def test_skip_bound_references_and_non_schema_fields_but_accept_meal_example():
    old = "我把手里的两周退餐单拿在手里，从头到尾又重新数了一遍。"
    new = "我拿着两周的退餐单，从头到尾又数了一遍。"
    article = parse_markdown("# 退餐\n\n图片依据。\n\n封面依据。\n\n" + old)
    suggestions = [
        edit("图片依据。", "改图。"), edit("封面依据。", "改封面。", "block-003"),
        {**edit(old, "两周。", "block-004"), "status": "active"},
        edit(old, new, "block-004"),
    ]
    changes, records = prepare_light_edits(article, suggestions, protected={"block-002", "block-003"})
    assert changes == {"block-004": new}
    assert len(records) == 1


def test_manual_edit_elsewhere_relocates_only_anchored_unchanged_spans():
    changes, records = prepare("原先。中间。后来。", edit("原先。", "起初。"), edit("后来。", "最后。"))
    block = "block-002"
    author = "🙂开头。" + changes[block]
    moved = reconcile_manual(records, block, changes[block], author)
    revised = author.replace("最后。", "我自己写的。")
    updated = reconcile_manual(moved, block, author, revised)
    assert [r["status"] for r in updated] == ["active", "manual"]
    restored, done = restore_light_edits(updated, {block: revised}, [records[0]["id"]])
    assert restored == {block: "🙂开头。原先。中间。我自己写的。"}
    assert [r["status"] for r in done] == ["restored", "manual"]
    with pytest.raises(ValueError):
        restore_light_edits(updated, {block: revised}, [records[1]["id"]])
    assert all(r["status"] == "active" for r in records)


@pytest.mark.parametrize("after", [
    "前。重写。后。", "前。后。", "前。新句。后。新句。", "新句。前。后。", "另起。新句。另结。", None,
])
def test_retyped_duplicate_moved_or_ambiguous_never_recovers_automatically(after):
    changes, records = prepare("前。旧句。后。", edit("旧句。", "新句。"))
    before = changes["block-002"]
    detached = reconcile_manual(records, "block-002", before, after)
    retyped = reconcile_manual(detached, "block-002", after, before)
    assert detached[0]["status"] == retyped[0]["status"] == "manual"
    with pytest.raises(ValueError):
        restore_light_edits(retyped, changes, [retyped[0]["id"]])


def test_partial_restores_must_not_make_another_span_ambiguous():
    changes, records = prepare("甲。丙。", edit("甲。", "乙。"), edit("丙。", "甲。"))
    assert changes == {"block-002": "乙。丙。"}
    assert len(records) == 1
    # Cross-boundary duplicate appears only with the middle edit reverted.
    changes, records = prepare("甲乙丙", edit("甲", "新丁"), edit("乙", "戊"), edit("丙", "丁乙"))
    assert changes == {"block-002": "新丁戊丙"}
    assert len(records) == 2


def test_manual_insertion_next_to_restored_span_can_create_a_duplicate():
    changes, records = prepare("甲丙末", edit("甲", "乙"), edit("末", "甲丁"))
    author = "乙丁丙甲丁"
    updated = reconcile_manual(records, "block-002", changes["block-002"], author)
    assert [r["status"] for r in updated] == ["active", "active"]
    restored, done = restore_light_edits(updated, {"block-002": author}, [records[0]["id"]])
    assert restored == {"block-002": "甲丁丙甲丁"}
    assert [r["status"] for r in done] == ["restored", "manual"]


def test_restore_any_order_and_all_at_once_across_blocks():
    body = "起初。过程很长。结尾。"
    changed, records = prepare(
        body + "\n\n另外。", edit("结尾。", "最后的结果。"), edit("起初。", "前。"),
        edit("过程很长。", "等了很久。"), edit("另外。", "补充。", "block-003"),
    )
    assert changed == {"block-002": "前。等了很久。最后的结果。", "block-003": "补充。"}
    ids = [r["id"] for r in records]
    assert len(ids) == 4
    all_at_once, _ = restore_light_edits(records, changed, ids)
    assert all_at_once == {"block-002": body, "block-003": "另外。"}
    for order in permutations(ids):
        blocks, current = changed.copy(), records
        for identifier in order:
            updates, current = restore_light_edits(current, blocks, [identifier])
            assert len(updates) == 1
            blocks.update(updates)
        assert blocks == all_at_once
        with pytest.raises(ValueError):
            restore_light_edits(current, blocks, ids)


def test_stale_or_invalid_requests_fail_without_partial_results():
    blocks, records = prepare("正文。\n\n别段。", edit("正文。", "改句。"), edit("别段。", "另改。", "block-003"))
    ids = [r["id"] for r in records]
    for invalid in (None, [], [None], [ids[0]] * 2, ["missing", ids[0]]):
        with pytest.raises(ValueError):
            restore_light_edits(records, blocks, invalid)
    for stale in (None, ["另改。"], "另改。手写。", "又变了。"):
        with pytest.raises(ValueError):
            restore_light_edits(records, {**blocks, "block-003": stale}, ids)
    with pytest.raises(ValueError):
        restore_light_edits([{**records[0], "offset": 1}, records[1]], blocks, ids)
    assert all(r["status"] == "active" for r in records)
