"""First-pass cover decisions must cite only the source the host actually read."""
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError
import yaml

from visual_director.brief_compiler import compile_editorial_brief
from visual_director.brief_errors import BriefDecisionError
from visual_director.cover_concept import CoverConcept, validate_cover_concept
from visual_director.editorial_brief import EditorialBrief, normalize_editorial_brief_for_article
from visual_director.parser import parse_markdown


ROOT = Path(__file__).resolve().parents[3]
ARTICLE = """# 留下的痕迹

纸张干了，夹在里面的叶子仍留下清楚的纹路。

![晾干的纸面](./private-photo.png)

- 橙色样本
- 蓝色样本

| 样本 | 观察 |
| --- | --- |
| 纸张 | 脉络清晰 |
"""


def make_concept(block="block-002", quote="叶子仍留下清楚的纹路。"):
    return {"scene": "一片卷起的叶子从纸面翘起，下方露出与它形状吻合的压纹。", "source_refs": [
        {"block_id": block, "quote": quote}
    ]}


def make_brief(**fields):
    raw = json.loads((ROOT / "samples/showcase/brief-01-campus-project-portfolio.json").read_text(encoding="utf-8"))
    return {**raw, "sections": [], "image_intents": [], **fields}


def test_first_pass_compiles_a_cover_decision_without_a_body_slot():
    article = parse_markdown(ARTICLE)
    concept = make_concept()
    raw = make_brief(cover_concept=concept)
    brief, adjustments = normalize_editorial_brief_for_article(raw, article)
    compiled = compile_editorial_brief(article, brief, history_window=5)
    assert not adjustments and not compiled["image_slots"]
    assert compiled["cover_concept"] == concept and article.image_reference_count == 1
    no_concept = compile_editorial_brief(article, make_brief(), history_window=5)
    assert "cover_concept" not in no_concept and not no_concept["image_slots"]


@pytest.mark.parametrize("block, quote, field", [
    ("block-099", "脉络清晰", "block_id"),
    ("block-002", "叶子没有留下清楚的纹路。", "quote"),
    ("block-003", "private-photo.png", "quote"),
    ("block-004", "样本蓝色", "quote"),
    ("block-005", "纸张脉络", "quote"),
])
def test_invalid_evidence_is_returned_for_host_repair(block, quote, field):
    with pytest.raises(BriefDecisionError) as failure:
        normalize_editorial_brief_for_article(make_brief(cover_concept=make_concept(block, quote)), parse_markdown(ARTICLE))
    assert failure.value.path == "cover_concept.source_refs[0]." + field


@pytest.mark.parametrize("block, quote", [("block-003", "晾干的纸面"), ("block-004", "蓝色样本"), ("block-005", "脉络清晰")])
def test_supports_real_captions_list_items_and_table_cells(block, quote):
    validate_cover_concept(CoverConcept.model_validate(make_concept(block, quote)), parse_markdown(ARTICLE))


@pytest.mark.parametrize("source, quote", [
    ("五个汉字只占**一个词元**。", "五个汉字只占一个词元"),
    ("五个汉字只占一个词元。", "五个汉字只占**一个词元**"),
    ("五个汉字只占**一个词元**。", "五个汉字只占**一个词元**"),
    ("记录：[五个**汉字**](https://example.test/(part)/private)只占一个词元。", "五个汉字只占一个词元"),
    ("空白接在[原词](./images/source)后。", "接在原词后"),
    ("可以选*任何*材质。", "可以选任何材质"),
    ("可以选任何材质。", "可以选*任何*材质"),
    (r"先看**表\*二\***。", "先看表*二*"),
    (r"先看**表\*二\***。", r"先看**表\*二\***"),
])
def test_visual_formatting_does_not_invalidate_source_or_rewrite_stored_quote(source, quote):
    parsed = parse_markdown("# 样本\n\n" + source)
    concept = make_concept(quote=quote)
    compiled = compile_editorial_brief(parsed, make_brief(cover_concept=concept), history_window=5)
    assert compiled["cover_concept"] == concept


@pytest.mark.parametrize("quote", [
    "private", "example.test", "https://example.test/", "secret", "[", "**", "** **", "](https",
    "占两个词元", "不占一个词元", "一 个词元", "2.5", "结束下一项",
])
def test_hidden_markdown_and_semantic_changes_are_not_evidence(quote):
    src = "# 样本\n\n- [五个汉字](https://example.test/wiki/(one)/private)只占**一个词元**，不是 3.52。 https://secret.example/raw 结束\n- 下一项"
    with pytest.raises(BriefDecisionError, match="quote"):
        validate_cover_concept(CoverConcept.model_validate(make_concept(quote=quote)), parse_markdown(src))


@pytest.mark.parametrize("updates", [{"scene":"  "}, {"scene":"叶" * 121}, {"source_refs":[]},
    {"source_refs":[{"block_id":"block-002","quote":"  "}]}, {"auto_generate":True}])
def test_malformed_concept_cannot_be_saved(updates):
    with pytest.raises(ValidationError):
        EditorialBrief.model_validate(make_brief(cover_concept={**make_concept(), **updates}))


def test_response_contract_preserves_optional_concept_shape():
    spec = yaml.safe_load((ROOT / "contracts/openapi-first-slice-v0.1.yaml").read_text(encoding="utf-8"))
    validator = Draft202012Validator({"components":spec["components"], "$ref":"#/components/schemas/PlanGenerationAccepted/properties/accepted_decisions"})
    receipt = {"basic_roles":{}, "images":[], "components":[]}
    assert validator.is_valid(receipt)
    assert validator.is_valid({**receipt, "cover_concept":make_concept()})
    assert not validator.is_valid({**receipt, "cover_concept":{"scene":"missing evidence"}})
