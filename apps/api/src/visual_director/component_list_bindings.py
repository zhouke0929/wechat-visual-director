"""One source-list contract for first planning, saved-plan validation and edits."""
from .brief_errors import BriefDecisionError
from .parser import ContentBlock


LIST_SIZE_LIMITS = {
    "numbered_insight": (2, 5), "logic_path": (3, 5),
    "action_checklist": (2, 10), "section_summary": (2, 6),
    "comparison_card": (2, 2), "before_after_timeline": (2, 2),
}
LIST_TYPES = {"ordered_list", "unordered_list"}


def full_list_bindings(kind: str, source: ContentBlock, path: str) -> dict[str, str | list[str]]:
    low, high = LIST_SIZE_LIMITS[kind]
    if (source.type not in LIST_TYPES or not low <= len(source.content) <= high
            or (kind == "logic_path" and source.type != "ordered_list")):
        raise BriefDecisionError(path, f"{kind} 需要 {low}–{high} 项的完整{'有序' if kind == 'logic_path' else ''}列表；"
                                 "不能截取原文，请调整条数或重新规划组件。")
    refs = [f"{source.id}:item:{n}" for n in range(len(source.content))]
    if kind == "comparison_card":
        return {"left": refs[0], "right": refs[1]}
    if kind == "before_after_timeline":
        return {"before": refs[0], "after": refs[1]}
    return {"items": refs}
