"""Frozen file contract for visual_director.theme_pack.v1.

Keep in sync with contracts/theme-pack-v1.schema.json, never with gallery
order. Runtime additions inherit their rendering until a new schema opts in.
"""
from types import MappingProxyType

THEME_PACK_SCHEMA_VERSION = "visual_director.theme_pack.v1"

V1_THEME_COMPONENTS = (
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
)

# Layout declaration order is used for reports. The field set and optional
# collection describe required bindings only when that layout is declared.
V1_LAYOUT_FIELDS = MappingProxyType({
    "hero": (frozenset({"title", "kicker"}), None),
    "heading": (frozenset({"title"}), None), "subheading": (frozenset({"title"}), None),
    "quote": (frozenset({"body"}), None), "lead": (frozenset({"body"}), None),
    "list": (frozenset(), "items"),
    "question_hook": (frozenset({"title"}), None),
    "numbered_insight": (frozenset(), "items"), "logic_path": (frozenset(), "items"),
    "action_checklist": (frozenset(), "items"), "section_summary": (frozenset(), "items"),
    "evidence_callout": (frozenset({"body"}), None), "warning_note": (frozenset({"body"}), None),
    "before_after_timeline": (frozenset({"left", "right"}), None),
    "comparison_card": (frozenset({"left", "right"}), None),
    "concept_explainer": (frozenset(), "entries"),
    "case_card": (frozenset({"title", "body"}), None), "faq_card": (frozenset({"title", "body"}), None),
    "divider": (frozenset(), None),
    "image_caption": (frozenset({"caption"}), None),
    "closing_cta": (frozenset({"body"}), None),
})
