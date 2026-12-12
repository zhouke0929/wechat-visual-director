from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .component_catalog import COMPONENT_CATALOG, PLAN_SCHEMA_VERSION, allowed_variants
from .basic_roles import BasicRoleAssignment, bind_basic_roles
from .brief_errors import BriefDecisionError
from .component_list_bindings import LIST_SIZE_LIMITS, LIST_TYPES, full_list_bindings
from .image_intent import build_visual_grammar, normalize_source_copy, structured_relationship
from .infographic_limits import MAX_INFOGRAPHIC_NODES, supports_node_count
from .parser import ContentBlock, ParsedArticle
from .visual_dna import IMAGE_STYLE_MANIFESTS


BLOCK_REF_RE = re.compile(r"^(block-\d{3})(?::item:(\d+))?$")


def _registered_pattern(values: Iterable[str]) -> str:
    return r"^(" + "|".join(re.escape(value) for value in dict.fromkeys(values)) + r")$"


STYLE_FAMILY_PATTERN = _registered_pattern(IMAGE_STYLE_MANIFESTS)
STYLE_TREATMENT_PATTERN = _registered_pattern(style["style_treatment"] for style in IMAGE_STYLE_MANIFESTS.values())
EDGE_TREATMENT_PATTERN = _registered_pattern(style["edge_treatment"] for style in IMAGE_STYLE_MANIFESTS.values())


class HistoryEvidence(BaseModel):
    recent_use_count: int = Field(default=0, ge=0)
    penalty_applied: bool = False
    component_use_count: int = Field(default=0, ge=0)
    selected_variant: str | None = None
    avoided_variant: str | None = None


class ComponentSlot(BaseModel):
    slot_id: str = Field(pattern=r"^slot-\d{3}$")
    anchor_block_id: str = Field(pattern=r"^block-\d{3}$")
    consume_block_ids: list[str] = Field(min_length=1)
    semantic_role: str
    component_type: str
    variant: str
    fallback_variant: str
    emphasis: str = Field(pattern=r"^(primary|secondary|subtle)$")
    content_bindings: dict[str, str | list[str]]
    selection_reason: str = Field(min_length=1)
    history_evidence: HistoryEvidence = Field(default_factory=HistoryEvidence)
    facts_locked: bool = True

    @model_validator(mode="after")
    def validate_component_contract(self) -> "ComponentSlot":
        if self.component_type not in COMPONENT_CATALOG:
            raise ValueError(f"未知组件类型：{self.component_type}")
        definition = COMPONENT_CATALOG[self.component_type]
        if self.variant not in allowed_variants(self.component_type):
            raise ValueError(f"未知组件变体：{self.component_type}.{self.variant}")
        if self.fallback_variant != definition["fallback_variant"]:
            raise ValueError(f"安全朴素版不匹配：{self.component_type}.{self.fallback_variant}")
        if self.semantic_role != self.component_type:
            raise ValueError("V0.3 中 semantic_role 必须与 component_type 一致")
        for role, cardinality in definition["required_bindings"].items():
            value = self.content_bindings.get(role)
            if value is None:
                raise ValueError(f"缺少内容绑定：{role}")
            if cardinality == "one" and not isinstance(value, str):
                raise ValueError(f"内容绑定 {role} 必须为单个引用")
            if cardinality == "many" and (not isinstance(value, list) or not value):
                raise ValueError(f"内容绑定 {role} 必须为非空引用数组")
        if not self.facts_locked:
            raise ValueError("V0.3 组件必须锁定原文事实")
        return self


class InfographicVisualGrammar(BaseModel):
    model_config = ConfigDict(extra="forbid")

    grammar_version: str = Field(
        default="infographic_visual_grammar.v0.1",
        pattern=r"^infographic_visual_grammar\.v0\.[12]$",
    )
    scene_metaphor: str = Field(default="单一语义场景", min_length=1, max_length=120)
    spatial_zones: list[str] = Field(default_factory=lambda: ["中央主场景", "四周留白"], max_length=5)
    node_visuals: list[str] = Field(default_factory=list, max_length=6)
    connector_language: str = Field(default="只保留一条主要视觉动线", min_length=1, max_length=120)
    label_budget: int = Field(default=14, ge=6, le=20)
    display_labels: list[str] = Field(default_factory=list, max_length=6)
    decorative_motifs: list[str] = Field(default_factory=list, max_length=5)
    text_mode: str = Field(default="label_only", pattern=r"^(label_only|verbatim_full_copy)$")
    title_mode: str = Field(default="semantic_suffix", pattern=r"^(semantic_suffix|none)$")
    content_occupancy: str = Field(default="dense_70_85", pattern=r"^dense_70_85$")
    edge_treatment: str = Field(
        default="open_illustrated_edge",
        pattern=EDGE_TREATMENT_PATTERN,
    )


class ArticleImageArtDirection(BaseModel):
    """Article-level visual direction shared by every image slot."""

    model_config = ConfigDict(extra="allow")

    schema_version: str = Field(default="article_image_art_direction.v0.1")
    visual_dna_schema_version: str = Field(default="visual_dna.v0.1")
    visual_system: str
    article_type: str
    style_family: str = Field(pattern=STYLE_FAMILY_PATTERN)
    style_treatment: str = Field(
        pattern=STYLE_TREATMENT_PATTERN,
    )
    palette_family: str
    palette_variant: str
    palette_roles: list[str] = Field(default_factory=list, max_length=5)
    surface_treatment: str
    edge_treatment: str = Field(
        pattern=EDGE_TREATMENT_PATTERN,
    )
    decorative_motifs: list[str] = Field(default_factory=list, max_length=5)
    composition_family: str
    scene_family: str
    tone: list[str] = Field(default_factory=list, max_length=4)
    visual_dna: dict[str, float] = Field(default_factory=dict)
    score: float = Field(default=0.0, ge=0.0, le=1.0)
    score_breakdown: dict[str, float] = Field(default_factory=dict)
    history_window_used: int = Field(default=0, ge=0, le=5)


class ImageVisualIntent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject: str = Field(min_length=1, max_length=160)
    visual_role: str = Field(
        default="establish_context",
        pattern=r"^(explain_sequence|compare_options|show_evolution|explain_framework|establish_context|create_emotional_pause)$",
    )
    learning_objective: str = Field(
        default="帮助读者理解当前章节的核心关系",
        min_length=1,
        max_length=180,
    )
    fact_anchors: list[str] = Field(default_factory=list, max_length=6)
    layout_family: str = Field(
        default="semantic_scene",
        pattern=r"^(semantic_scene|linear_progression|binary_comparison|comparison_matrix|hierarchical_layers|hub_spoke|structural_breakdown|timeline|pathway)$",
    )
    composition: str = Field(pattern=r"^(branching|layered|wide_scene|centered)$")
    style_family: str = Field(pattern=STYLE_FAMILY_PATTERN)
    style_treatment: str = Field(
        default="tactile_editorial_collage",
        pattern=STYLE_TREATMENT_PATTERN,
    )
    palette_role: str = Field(default="plan_palette", pattern=r"^plan_palette$")
    palette_roles: list[str] = Field(default_factory=list, max_length=5)
    palette_intent: list[str] = Field(default_factory=list, max_length=5)
    tone: list[str] = Field(default_factory=list, max_length=4)
    negative_space: str = Field(pattern=r"^(none|lower_right|lower_third)$")
    visual_grammar: InfographicVisualGrammar = Field(default_factory=InfographicVisualGrammar)
    intent_version: str = Field(default="image_visual_intent.v2", pattern=r"^image_visual_intent\.v[234]$")
    article_type: str = Field(
        default="viewpoint_trend",
        pattern=r"^(data_policy|tutorial_steps|viewpoint_trend|lively_growth)$",
    )
    article_art_direction: ArticleImageArtDirection | None = None


class ImageFactBindings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title_ref: str | None = None
    item_refs: list[str] = Field(default_factory=list, max_length=MAX_INFOGRAPHIC_NODES)
    facts_locked: bool = True
    # Only written for an edited v4 slot. Missing on all legacy/pinned requests.
    source_cardinality_changed: bool = False


class ImageHistoryEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recent_use_count: int = Field(default=0, ge=0)
    avoided_style_family: str | None = None
    penalty_applied: bool = False


class ImageSlotPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    image_slot_id: str = Field(pattern=r"^image-slot-\d{3}$")
    anchor_block_id: str = Field(pattern=r"^block-\d{3}$")
    source_block_ids: list[str] = Field(min_length=1)
    source_fingerprint: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    placement: str = Field(default="after_anchor", pattern=r"^after_anchor$")
    purpose: str = Field(pattern=r"^(atmosphere|structured_infographic)$")
    required: bool = False
    reason: str = Field(min_length=1, max_length=240)
    aspect_ratio: str = Field(pattern=r"^(4:3|16:9)$")
    visual_intent: ImageVisualIntent
    fact_bindings: ImageFactBindings = Field(default_factory=ImageFactBindings)
    history_evidence: ImageHistoryEvidence = Field(default_factory=ImageHistoryEvidence)

    @model_validator(mode="after")
    def validate_image_contract(self) -> "ImageSlotPlan":
        if self.required:
            raise ValueError("V0.5 自动图片必须允许跳过")
        if self.anchor_block_id not in self.source_block_ids:
            raise ValueError("图片锚点必须包含在 source_block_ids 中")
        if not self.fact_bindings.facts_locked:
            raise ValueError("图片事实绑定必须锁定原文")
        if self.purpose == "structured_infographic":
            if not supports_node_count(len(self.fact_bindings.item_refs)):
                raise ValueError("结构信息图必须绑定 2–5 个原文节点")
            if self.visual_intent.intent_version == "image_visual_intent.v4":
                structured_relationship(self.visual_intent.visual_role, self.visual_intent.layout_family,
                                        len(self.fact_bindings.item_refs))
                labels = self.visual_intent.visual_grammar.display_labels
                facts = self.visual_intent.fact_anchors
                if (len(facts) != len(self.fact_bindings.item_refs) or len(labels) != len(facts)
                        or any(not label or label not in normalize_source_copy(fact) for label, fact in zip(labels, facts))):
                    raise ValueError("结构信息图必须为每个节点带有已锁定的原文事实及上图标签")
            elif self.visual_intent.layout_family == "semantic_scene":
                self.visual_intent.layout_family = "linear_progression"
            if self.visual_intent.visual_role in {"establish_context", "create_emotional_pause"}:
                self.visual_intent.visual_role = "explain_sequence"
            if not self.visual_intent.visual_grammar.display_labels and self.visual_intent.fact_anchors:
                self.visual_intent.visual_grammar = InfographicVisualGrammar.model_validate(
                    build_visual_grammar(
                        layout_family=self.visual_intent.layout_family,
                        fact_anchors=self.visual_intent.fact_anchors,
                        style_family=self.visual_intent.style_family,
                        article_type=self.visual_intent.article_type,
                        legacy_replay=True,
                    )
                )
        elif self.fact_bindings.item_refs or self.fact_bindings.title_ref:
            raise ValueError("氛围图不得绑定需要叠加的关键事实")
        elif self.visual_intent.fact_anchors or self.visual_intent.visual_grammar.display_labels:
            raise ValueError("氛围图不得携带需要模型绘制的事实锚点")
        return self


class VisualPlanContract(BaseModel):
    model_config = ConfigDict(extra="allow")

    schema_version: str = PLAN_SCHEMA_VERSION
    revision: int = Field(default=1, ge=1)
    undo_stack: list[int] = Field(default_factory=list)
    task_id: str | None = None
    component_library_version: str
    renderer_version: str
    history_window: int = Field(ge=1, le=20)
    slots: list[ComponentSlot] = Field(default_factory=list)
    image_slots: list[ImageSlotPlan] = Field(default_factory=list, max_length=3)

    @model_validator(mode="after")
    def validate_slots(self) -> "VisualPlanContract":
        if self.schema_version not in {"visual_plan.v0.4", PLAN_SCHEMA_VERSION}:
            raise ValueError(f"不支持的 VisualPlan 版本：{self.schema_version}")
        slot_ids = [slot.slot_id for slot in self.slots]
        if len(slot_ids) != len(set(slot_ids)):
            raise ValueError("slot_id 不能重复")
        consumed: set[str] = set()
        for slot in self.slots:
            overlap = consumed.intersection(slot.consume_block_ids)
            if overlap:
                raise ValueError(f"内容块被多个组件重复消费：{sorted(overlap)}")
            consumed.update(slot.consume_block_ids)
        image_slot_ids = [slot.image_slot_id for slot in self.image_slots]
        if len(image_slot_ids) != len(set(image_slot_ids)):
            raise ValueError("image_slot_id 不能重复")
        for image_slot in self.image_slots:
            for component_slot in self.slots:
                if image_slot.anchor_block_id in component_slot.consume_block_ids:
                    if image_slot.anchor_block_id != component_slot.consume_block_ids[-1]:
                        raise ValueError("图片不得插入组件消费内容的中间")
        return self


def _binding_refs(slot: ComponentSlot) -> list[str]:
    refs: list[str] = []
    for value in slot.content_bindings.values():
        refs.extend(value if isinstance(value, list) else [value])
    return refs


def _expected_list_fields(kind: str, source_ids: list[str], blocks: dict[str, ContentBlock],
                          path: str) -> dict[str, str | list[str]] | None:
    """A two-paragraph comparison is not a list. Never retarget an existing slot."""
    if kind not in LIST_SIZE_LIMITS:
        if any(key in blocks and blocks[key].type in LIST_TYPES for key in source_ids):
            raise BriefDecisionError(path, f"{kind} 不能消费原文列表并只展示部分条目。")
        return None
    if kind == "comparison_card" and len(source_ids) == 2 and all(
        key in blocks and blocks[key].type == "paragraph" for key in source_ids
    ):
        return None
    if len(source_ids) != 1 or source_ids[0] not in blocks or blocks[source_ids[0]].type not in LIST_TYPES:
        raise BriefDecisionError(path, "列表组件必须完整绑定同一个原文列表，不能改绑、合并或截取来源。")
    return full_list_bindings(kind, blocks[source_ids[0]], path)


def rebind_component_lists(plan: dict[str, Any], parsed: ParsedArticle) -> None:
    """After a content edit, project the approved list and every item in its new order."""
    if "basic_roles" not in plan:
        return
    blocks = {block.id: block for block in parsed.blocks}
    for i, slot in enumerate(plan.get("slots", [])):
        fields = _expected_list_fields(slot["component_type"], slot["consume_block_ids"], blocks,
                                       f"slots[{i}].content_bindings")
        if fields is not None:
            slot["content_bindings"] = fields


def validate_plan_for_article(plan: dict[str, Any], parsed: ParsedArticle) -> dict[str, Any]:
    contract = VisualPlanContract.model_validate(plan)
    blocks = {block.id: block for block in parsed.blocks}
    if "basic_roles" in plan:
        roles = plan["basic_roles"]
        if not isinstance(roles, dict):
            raise ValueError("基础角色必须是原文块到角色的明确映射，未选择时使用空对象")
        if roles:
            bind_basic_roles([BasicRoleAssignment(block_id=k, role=v) for k, v in roles.items()], parsed,
                             {ref for slot in contract.slots for ref in slot.consume_block_ids})
    for i, slot in enumerate(contract.slots):
        if "basic_roles" in plan:
            path = f"slots[{i}].content_bindings"
            fields = _expected_list_fields(slot.component_type, slot.consume_block_ids, blocks, path)
            if fields is not None and slot.content_bindings != fields:
                raise BriefDecisionError(path, "必须按原文顺序完整绑定同一列表的每一项，不能漏项、重复或调换。")
        if slot.anchor_block_id not in blocks:
            raise ValueError(f"锚点内容块不存在：{slot.anchor_block_id}")
        if slot.anchor_block_id != slot.consume_block_ids[0]:
            raise ValueError("anchor_block_id 必须是第一个消费块")
        for block_id in slot.consume_block_ids:
            if block_id not in blocks:
                raise ValueError(f"消费内容块不存在：{block_id}")
            block = blocks[block_id]
            if (
                contract.schema_version == PLAN_SCHEMA_VERSION
                and block.type == "heading"
                and (block.level or 0) <= 2
            ):
                raise ValueError(
                    f"文章 H1/H2 属于受保护结构，不得被组件消费：{block_id}"
                )
        for reference in _binding_refs(slot):
            match = BLOCK_REF_RE.fullmatch(reference)
            if not match:
                raise ValueError(f"内容绑定引用格式错误：{reference}")
            block_id, item_index = match.groups()
            if block_id not in blocks:
                raise ValueError(f"内容绑定跨出当前任务：{reference}")
            if block_id not in slot.consume_block_ids:
                raise ValueError(f"内容绑定未包含在消费块中：{reference}")
            if item_index is not None:
                block = blocks[block_id]
                if block.type not in {"ordered_list", "unordered_list"}:
                    raise ValueError(f"非列表内容不能使用 item 引用：{reference}")
                if int(item_index) >= len(block.content):
                    raise ValueError(f"列表项不存在：{reference}")
    for image_slot in contract.image_slots:
        for block_id in image_slot.source_block_ids:
            if block_id not in blocks:
                raise ValueError(f"图片来源内容块不存在：{block_id}")
        refs = image_slot.fact_bindings.item_refs
        changed_count = image_slot.fact_bindings.source_cardinality_changed
        if image_slot.purpose == "structured_infographic" and image_slot.visual_intent.intent_version == "image_visual_intent.v4":
            source_id = refs[0].partition(":item:")[0]
            source = blocks.get(source_id)
            if not source or source.type not in {"ordered_list", "unordered_list"} or refs != [
                f"{source_id}:item:{i}" for i in range(len(refs))
            ]:
                raise ValueError("信息图须完整绑定同一份原文列表")
            if (len(refs) != len(source.content)) != changed_count:
                raise ValueError("信息图节点数与原文不一致，请重新规划")
        elif changed_count:
            raise ValueError("只有新版结构图可标记为需要重新规划")
        references = [
            reference
            for reference in [image_slot.fact_bindings.title_ref, *image_slot.fact_bindings.item_refs]
            if reference is not None
        ]
        for reference in references:
            match = BLOCK_REF_RE.fullmatch(reference)
            if not match:
                raise ValueError(f"图片事实引用格式错误：{reference}")
            block_id, item_index = match.groups()
            if block_id not in blocks:
                raise ValueError(f"图片事实引用跨出当前任务：{reference}")
            if block_id not in image_slot.source_block_ids:
                raise ValueError(f"图片事实引用未包含在来源块中：{reference}")
            if item_index is not None:
                block = blocks[block_id]
                if block.type not in {"ordered_list", "unordered_list"}:
                    raise ValueError(f"图片非列表内容不能使用 item 引用：{reference}")
                if not changed_count and int(item_index) >= len(block.content):
                    raise ValueError(f"图片列表项不存在：{reference}")
        if image_slot.purpose != "structured_infographic":
            continue
        if changed_count:
            # This is an inert, non-generatable slot: preserve the original
            # locked facts, including now-missing nodes, rather than inventing a rebind.
            continue
        recovered_anchors = []
        for reference in image_slot.fact_bindings.item_refs:
            block_id, _, item_index = reference.partition(":item:")
            if not item_index:
                raise ValueError("图片事实节点必须绑定原文列表项")
            recovered_anchors.append(" ".join(str(blocks[block_id].content[int(item_index)]).split()))
        if not image_slot.visual_intent.fact_anchors:
            image_slot.visual_intent.fact_anchors = recovered_anchors
            image_slot.visual_intent.visual_grammar = InfographicVisualGrammar.model_validate(
                build_visual_grammar(
                    layout_family=image_slot.visual_intent.layout_family,
                    fact_anchors=recovered_anchors,
                    style_family=image_slot.visual_intent.style_family,
                    article_type=image_slot.visual_intent.article_type,
                    legacy_replay=True,
                )
            )
        # Older plans persisted only the first 120 characters of each fact.
        if len(recovered_anchors) != len(image_slot.visual_intent.fact_anchors):
            raise ValueError("图片事实锚点数量与原文节点数量不符")
        for fact_anchor, source in zip(image_slot.visual_intent.fact_anchors, recovered_anchors):
            if fact_anchor != source and (image_slot.visual_intent.intent_version == "image_visual_intent.v4" or fact_anchor != source[:120]):
                raise ValueError(f"图片事实锚点未逐字绑定原文：{fact_anchor}")
        normalized_anchors = [
            normalize_source_copy(value)
            for value in image_slot.visual_intent.fact_anchors
        ]
        labels = image_slot.visual_intent.visual_grammar.display_labels
        if len(labels) != len(normalized_anchors):
            raise ValueError("图片短标签数量与原文节点数量不符")
        for display_label, anchor in zip(labels, normalized_anchors):
            if not display_label or display_label not in anchor:
                raise ValueError(f"图片短标签未逐字绑定事实锚点：{display_label}")
    validated = contract.model_dump(mode="json")
    for image in validated["image_slots"]:
        if image["source_fingerprint"] is None:
            del image["source_fingerprint"]
        if not image["fact_bindings"]["source_cardinality_changed"]:
            del image["fact_bindings"]["source_cardinality_changed"]
    return validated
