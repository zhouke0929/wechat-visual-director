from __future__ import annotations

import copy
from typing import Literal, NoReturn

from pydantic import BaseModel, ConfigDict, Field, model_validator
from .basic_roles import BasicRoleAssignment

from .brief_errors import BriefDecisionError
from .component_list_bindings import full_list_bindings, LIST_SIZE_LIMITS
from .cover_concept import CoverConcept, validate_cover_concept
from .infographic_limits import MAX_INFOGRAPHIC_NODES, supports_node_count
from .image_intent import (
    normalize_source_copy, readable_node_copy, source_bound_label, structured_relationship, unsafe_node_excerpt,
)
from .parser import ContentBlock, ParsedArticle


EDITORIAL_BRIEF_SCHEMA_VERSION = "editorial_brief.v0.1"
EDITORIAL_BRIEF_NORMALIZER_VERSION = "editorial_brief_normalizer.v0.12-cover-concept"
MAX_BRIEF_SECTIONS = 12

ArticleType = Literal["data_policy", "tutorial_steps", "viewpoint_trend", "lively_growth"]
ComponentIntent = Literal[
    "plain",
    "question_hook",
    "numbered_insight",
    "evidence_callout",
    "before_after_timeline",
    "logic_path",
    "concept_explainer",
    "case_card",
    "warning_note",
    "action_checklist",
    "faq_card",
    "comparison_card",
    "section_summary",
]


class ArticleAnalysis(BaseModel):
    model_config = ConfigDict(extra="forbid")

    article_type: ArticleType
    audience: list[str] = Field(min_length=1, max_length=4)
    reader_task: str = Field(min_length=1, max_length=120)
    narrative: str = Field(min_length=1, max_length=160)


class SectionBrief(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_block_ids: list[str] = Field(min_length=1, max_length=8)
    semantic_role: Literal[
        "reader_question",
        "key_evidence",
        "action_step",
        "comparison",
        "concept",
        "logic_sequence",
        "case",
        "warning",
        "checklist",
        "faq",
        "summary",
        "plain_narrative",
    ]
    visual_priority: Literal["low", "medium", "high"]
    component_intent: ComponentIntent
    reasoning: str = Field(min_length=1, max_length=240)


class ImageIntent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    anchor_block_id: str = Field(pattern=r"^block-\d{3}$")
    source_block_ids: list[str] = Field(min_length=1, max_length=6)
    purpose: Literal["atmosphere", "structured_infographic"]
    necessity: Literal["optional", "recommended"]
    aspect_ratio: Literal["4:3", "16:9"]
    visual_metaphor: str = Field(min_length=1, max_length=160)
    visual_role: Literal[
        "explain_sequence",
        "compare_options",
        "show_evolution",
        "explain_framework",
        "establish_context",
        "create_emotional_pause",
    ] | None = None
    learning_objective: str | None = Field(default=None, min_length=1, max_length=180)
    display_labels: list[str] = Field(default_factory=list, max_length=MAX_INFOGRAPHIC_NODES,
        description="结构信息图专用：按绑定列表原序逐项选取连续原文短语；完整表达该节点，勿改写。")
    layout_family: Literal[
        "semantic_scene",
        "linear_progression",
        "binary_comparison",
        "comparison_matrix",
        "hierarchical_layers",
        "hub_spoke",
        "structural_breakdown",
        "timeline",
        "pathway",
    ] | None = None
    forbidden_elements: list[
        Literal[
            "text_in_model_image",
            "qr_code",
            "logo",
            "official_seal",
            "fabricated_data",
            "brand_cta",
        ]
    ] = Field(min_length=3, max_length=6)

    @model_validator(mode="after")
    def validate_image_safety(self) -> "ImageIntent":
        if self.anchor_block_id not in self.source_block_ids:
            raise ValueError("图片锚点必须包含在 source_block_ids 中")
        required = {"text_in_model_image", "qr_code", "logo"}
        if not required.issubset(set(self.forbidden_elements)):
            raise ValueError("图片禁用项必须包含文字、二维码和 Logo")
        return self


class ArtDirection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tone: list[str] = Field(min_length=1, max_length=4)
    palette_roles: list[
        Literal[
            "deep_navy",
            "muted_teal",
            "warm_ivory",
            "coral_accent",
            "sunlit_yellow",
            "soft_sky",
        ]
    ] = Field(min_length=2, max_length=5)
    # The planner's advisory vocabulary stays stable. The confirmed theme
    # resolves the actual image style separately, including newer recipes.
    style_family: Literal[
        "editorial_paper_cut",
        "soft_flat_illustration",
        "clean_3d_geometry",
        "editorial_tech_collage",
        "oriental_ink_folio",
        "archival_halftone_collage",
        "graphic_poster_collage",
        "botanical_field_illustration",
        "executive_signal_editorial",
        "cinematic_storyboard_collage",
    ]
    avoid_recent_patterns: list[str] = Field(max_length=5)


class _BriefFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["editorial_brief.v0.1"]
    article: ArticleAnalysis
    basic_roles: list[BasicRoleAssignment] = Field(default_factory=list)
    sections: list[SectionBrief] = Field(max_length=MAX_BRIEF_SECTIONS)
    image_intents: list[ImageIntent] = Field(max_length=3)
    cover_concept: CoverConcept | None = None
    art_direction: ArtDirection
    facts_locked: Literal[True]


class EditorialBrief(_BriefFields):
    @model_validator(mode="after")
    def validate_brief_limits(self) -> "EditorialBrief":
        strong_sections = [section for section in self.sections if section.component_intent != "plain"]
        if len(strong_sections) > 6:
            raise ValueError("每篇文章的强组件建议不能超过 6 个")
        anchors = [intent.anchor_block_id for intent in self.image_intents]
        if len(anchors) != len(set(anchors)):
            raise ValueError("同一个内容块不能放置多个图片槽")
        return self


def is_component_heading(block: ContentBlock) -> bool:
    """Only body subheadings may be transformed into semantic components.

    H1 is the article title and H2 defines the primary article skeleton.  Both
    must remain visible, stable structural assets (D85).
    """
    return block.type == "heading" and (block.level or 0) >= 3


def resolve_section_bindings(
    section: SectionBrief, blocks: dict[str, ContentBlock], index: int,
) -> dict[str, str | list[str]]:
    """Bind only explicitly selected material. Meaning belongs to the host."""
    path = f"sections[{index}].source_block_ids"
    ids = section.source_block_ids
    kind = section.component_intent

    def invalid(reason: str) -> NoReturn:
        raise BriefDecisionError(path, f"{kind}：{reason}；请宿主明确选择原文引用或改用 plain。")

    if set(ids) - blocks.keys() or len(set(ids)) != len(ids):
        invalid(f"block_id 不存在或重复：{ids}")
    if kind == "plain":
        return {}
    source = [b for b in blocks.values() if b.id in ids]
    headings = [b for b in source if is_component_heading(b)]
    paragraphs = [b for b in source if b.type == "paragraph"]
    lists = [b for b in source if b.type in {"ordered_list", "unordered_list"}]
    positions = {key: pos for pos, key in enumerate(blocks)}
    if kind == "question_hook":
        if len(headings) != 1:
            invalid("请指定一个 H3–H6 小标题，H1/H2 不可消费")
        return {"title": headings[0].id}
    if kind in {"evidence_callout", "warning_note"}:
        texts = [b for b in source if b.type in {"quote", "paragraph"}]
        if len(texts) != 1:
            invalid("请指定唯一要突出的正文或引用段")
        return {"evidence" if kind == "evidence_callout" else "body": texts[0].id}
    if kind in {"concept_explainer", "case_card", "faq_card"}:
        parts = [b for b in source if b.type != "heading" or is_component_heading(b)]
        # H1/H2 can be context but never move. Do not compact separated
        # pairs into one card: intervening source blocks would move past it.
        max_pairs = 4 if kind == "concept_explainer" else 1
        if not (2 <= len(parts) <= max_pairs * 2 and len(parts) % 2 == 0
                and positions[parts[-1].id] - positions[parts[0].id] == len(parts) - 1):
            invalid("请只引用紧邻的小标题及解释段；多组必须逐组明确且连续")
        heads, bodies = parts[::2], parts[1::2]
        if not all(is_component_heading(h) and b.type == "paragraph" for h, b in zip(heads, bodies)):
            invalid("每组应是 H3–H6 标题及其紧随段落")
        if kind == "faq_card":
            return {"question": heads[0].id, "answer": bodies[0].id}
        if kind == "case_card":
            return {"title": heads[0].id, "body": bodies[0].id}
        fields: dict[str, str | list[str]] = {"title": heads[0].id, "definition": bodies[0].id}
        if len(heads) > 1:
            fields.update(related_titles=[h.id for h in heads[1:]], related_definitions=[p.id for p in bodies[1:]])
        return fields
    if kind == "comparison_card" and not lists:
        if len(paragraphs) != 2 or positions[paragraphs[1].id] != positions[paragraphs[0].id] + 1:
            invalid("请明确指定两个相邻原文段落或完整的两项列表，不能代选其中两方")
        return {"left": paragraphs[0].id, "right": paragraphs[1].id}
    if kind == "comparison_card" and lists and len(paragraphs) >= 2:
        invalid("同时包含两个段落与列表，无法唯一确定对比双方")
    if kind not in LIST_SIZE_LIMITS:
        invalid("不支持的组件")
    if len(lists) != 1:
        invalid("请指定唯一完整的原文列表")
    return full_list_bindings(kind, lists[0], path)


def bound_source_ids(parsed: ParsedArticle, bindings: dict[str, str | list[str]]) -> list[str]:
    refs = {r.split(":item:", 1)[0] for value in bindings.values()
            for r in (value if isinstance(value, list) else [value])}
    return [b.id for b in parsed.blocks if b.id in refs]


def _validate_section_decisions(sections: list[SectionBrief], parsed: ParsedArticle) -> list[list[str]]:
    from .plan_envelope import article_strong_limit

    blocks = {b.id: b for b in parsed.blocks}
    plain = {r for s in sections if s.component_intent == "plain" for r in s.source_block_ids}
    positions = {key: i for i, key in enumerate(blocks)}
    owners: dict[int, int] = {}
    active = []
    for i, section in enumerate(sections):
        bindings = resolve_section_bindings(section, blocks, i)
        if not bindings:
            continue
        refs = bound_source_ids(parsed, bindings)
        path = f"sections[{i}].source_block_ids"
        if overlap := plain.intersection(refs):
            raise BriefDecisionError(path, f"{sorted(overlap)} 同时被指定为 plain 与强组件，请保留一种决定。")
        for key in refs:
            pos = positions[key]
            if pos in owners:
                raise BriefDecisionError(path, f"{key} 已由 sections[{owners[pos]}] 消费，请消除重复选择。")
            for near in (pos - 1, pos + 1):
                if near in owners:
                    raise BriefDecisionError(path, f"该选择与 sections[{owners[near]}] 的强组件相邻，请保留正文缓冲或重选。")
        for key in refs:
            owners[positions[key]] = i
        active.append(refs)
    limit = article_strong_limit(parsed)
    if len(active) > limit:
        raise BriefDecisionError("sections", f"本篇最多 {limit} 个强组件，当前 {len(active)} 个；请宿主决定保留哪些。")
    return active


def infographic_fact_list(intent: ImageIntent, blocks: dict[str, ContentBlock], path: str) -> ContentBlock:
    """Bind one complete factual list, never interpret the insertion anchor as a fact selector."""
    lists = [b for b in blocks.values() if b.id in intent.source_block_ids
             and b.type in {"ordered_list", "unordered_list"} and supports_node_count(len(b.content))]
    if not lists:
        raise BriefDecisionError(path + ".source_block_ids", "信息图须绑定 2–5 项完整原文列表；请修订引用或取消此图，不会改成氛围图。")
    labels = intent.display_labels
    if labels:
        lists = [b for b in lists if len(b.content) == len(labels) and all(
            source_bound_label(label, str(item)) for label, item in zip(labels, b.content)
        )]
        if not lists:
            raise BriefDecisionError(path + ".display_labels", "上图标签需逐项、按序出自同一份完整原文列表，每项不超过 32 字。")
    if len(lists) != 1:
        raise BriefDecisionError(path + ".source_block_ids", "配图引用含多份可能的事实列表，请只引用目标列表或给出能唯一定位的完整标签。")
    chosen = lists[0]
    # Resolve the source first. Filtering ambiguous lists by label safety
    # would silently move a proposal to a different list.
    unsafe = [i for i, (label, item) in enumerate(zip(labels, chosen.content))
              if unsafe_node_excerpt(str(item), label)]
    if unsafe:
        positions = "、".join(str(i + 1) for i in unsafe)
        raise BriefDecisionError(
            f"{path}.display_labels[{unsafe[0]}]",
            f"请核对 {chosen.id} 第 {positions} 项：短句可能丢失否定、适用范围、时间或数量。"
            "保留完整条件和单位，优先用原句；32 字内说不清就取消此图，保留正文。",
        )
    if not labels and (len(chosen.content) == 5 or not readable_node_copy([normalize_source_copy(v) for v in chosen.content])):
        raise BriefDecisionError(path + ".display_labels", "五节点或长句需要宿主逐项选取保留原义的原文标签，不能自动截取；也可取消此图。")
    try:
        structured_relationship(intent.visual_role, intent.layout_family, len(chosen.content))
    except ValueError as exc:
        raise BriefDecisionError(path + (".layout_family" if intent.layout_family else ".visual_role"), str(exc)) from exc
    return chosen


def _prepare_image_intents(intents: list, block_ids: set[str]) -> list:
    kept = []
    anchors: set[str] = set()
    for index, intent in enumerate(intents):
        if not isinstance(intent, dict):
            kept.append(intent)  # Leave malformed shapes to schema validation.
            continue
        anchor = intent.get("anchor_block_id")
        refs = intent.get("source_block_ids")
        if isinstance(anchor, str) and anchor not in block_ids:
            raise BriefDecisionError(f"image_intents[{index}].anchor_block_id", "配图锚点不存在，请重新选择本稿原文。")
        if isinstance(refs, list) and any(isinstance(ref, str) and ref not in block_ids for ref in refs):
            raise BriefDecisionError(f"image_intents[{index}].source_block_ids", "配图来源不存在，请重新选择本稿原文。")
        if isinstance(anchor, str) and anchor in anchors:
            raise BriefDecisionError(f"image_intents[{index}].anchor_block_id", "配图锚点重复，请决定保留哪张图或重选锚点。")
        labels = intent.get("display_labels", [])
        if "display_labels" in intent and (
            (labels and intent.get("purpose") != "structured_infographic")
            or not isinstance(labels, list) or len(labels) > MAX_INFOGRAPHIC_NODES
            or not all(isinstance(label, str) for label in labels)
        ):
            raise BriefDecisionError(f"image_intents[{index}].display_labels", "上图标签须为结构信息图的 2–5 项原文短句。")
        if isinstance(anchor, str) and anchor in block_ids and isinstance(refs, list) and anchor not in refs:
            raise BriefDecisionError(f"image_intents[{index}].source_block_ids", "图片来源须包含放置锚点；请宿主确认，不自动扩大事实来源。")
        forbidden = intent.get("forbidden_elements")
        if not isinstance(forbidden, list):
            forbidden = []
        for required in ("text_in_model_image", "qr_code", "logo"):
            if required not in forbidden:
                forbidden.append(required)
        intent["forbidden_elements"] = forbidden[:6]
        if isinstance(anchor, str):
            anchors.add(anchor)
        kept.append(intent)
    return kept


def normalize_editorial_brief_for_article(
    brief: EditorialBrief | dict,
    parsed: ParsedArticle,
) -> tuple[EditorialBrief, list[dict[str, str]]]:
    """Prepare protocol defaults; return editorial conflicts to their author."""
    blocks = {block.id: block for block in parsed.blocks}
    block_ids = set(blocks)
    adjustments: list[dict[str, str]] = []
    prepared = brief.model_dump(mode="python") if isinstance(brief, EditorialBrief) else copy.deepcopy(brief)
    if isinstance(prepared.get("image_intents"), list):
        prepared["image_intents"] = _prepare_image_intents(prepared["image_intents"], block_ids)
    # Validate the individual fields now, the whole-plan constraints only
    # after resolving bad references, collisions and the article budget.
    normalized = _BriefFields.model_validate(prepared)
    active_components = _validate_section_decisions(normalized.sections, parsed)

    normalized_images: list[ImageIntent] = []
    used_anchors: set[str] = set()
    for index, intent in enumerate(normalized.image_intents):
        missing = set(intent.source_block_ids) - block_ids
        if missing:
            raise ValueError(f"图片建议引用了不存在的原文块：{sorted(missing)}")
        containing_component = next(
            (
                consumed_blocks
                for consumed_blocks in active_components
                if intent.anchor_block_id in consumed_blocks
                and intent.anchor_block_id != consumed_blocks[-1]
            ),
            None,
        )
        if containing_component:
            safe_anchor = containing_component[-1]
            if safe_anchor in intent.source_block_ids and safe_anchor not in used_anchors:
                previous_anchor = intent.anchor_block_id
                intent.anchor_block_id = safe_anchor
                adjustments.append(
                    {
                        "code": "image_anchor_moved_after_component",
                        "location": f"image_intents[{index}]",
                        "from": previous_anchor,
                        "reason": "图片不能插入组件消费内容的中间",
                    }
                )
            else:
                raise BriefDecisionError(f"image_intents[{index}].anchor_block_id", "图片位于组件内部且无法按原引用置于组件之后，请重选锚点。")
        if intent.anchor_block_id in used_anchors:
            raise BriefDecisionError(f"image_intents[{index}].anchor_block_id", "规范化后图片锚点重复，请重新选择。")
        used_anchors.add(intent.anchor_block_id)
        normalized_images.append(intent)

    normalized.image_intents = normalized_images
    return validate_editorial_brief_for_article(normalized.model_dump(), parsed), adjustments


def validate_editorial_brief_for_article(
    brief: EditorialBrief | dict,
    parsed: ParsedArticle,
) -> EditorialBrief:
    contract = brief if isinstance(brief, EditorialBrief) else EditorialBrief.model_validate(brief)
    blocks = {block.id: block for block in parsed.blocks}
    block_ids = set(blocks)
    _validate_section_decisions(contract.sections, parsed)
    if contract.cover_concept is not None:
        validate_cover_concept(contract.cover_concept, parsed)

    for index, intent in enumerate(contract.image_intents):
        missing = set(intent.source_block_ids) - block_ids
        if missing:
            raise ValueError(f"图片建议引用了不存在的原文块：{sorted(missing)}")
        if intent.purpose == "structured_infographic":
            infographic_fact_list(intent, blocks, f"image_intents[{index}]")
        elif intent.layout_family not in (None, "semantic_scene") or intent.visual_role not in (None, "establish_context", "create_emotional_pause"):
            raise BriefDecisionError(f"image_intents[{index}].purpose", "氛围图与指定关系或布局不一致，请明确配图用途。")

    return contract
