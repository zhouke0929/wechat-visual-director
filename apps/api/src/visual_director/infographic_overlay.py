from __future__ import annotations

from typing import Any

from .infographic_limits import supports_node_count
from .parser import ParsedArticle


class InfographicOverlayError(RuntimeError):
    pass


def current_list_copy(parsed: ParsedArticle, bindings: dict[str, Any]) -> tuple[str, list[str]]:
    """The current source of a v4 slot, even after it ceased to fit the planned shape."""
    refs = bindings.get("item_refs") or []
    source_id = refs[0].partition(":item:")[0] if refs else None
    blocks = {b.id: b for b in parsed.blocks}
    source = blocks.get(source_id)
    if not source or source.type not in {"ordered_list", "unordered_list"}:
        raise InfographicOverlayError("配图对应的列表不存在，请重排配图、上传新图或跳过。")
    heading = blocks.get(bindings.get("title_ref"))
    if not heading:
        before = parsed.blocks[:parsed.blocks.index(source)]
        heading = next((b for b in reversed(before) if b.type == "heading" and b.level != 1), None)
    return (str(heading.content) if heading else "原文图解"), list(source.content)


def resolve_overlay_copy(parsed: ParsedArticle, fact_bindings: dict[str, Any], *, intent_version: str | None = None) -> tuple[str, list[str]]:
    """Resolve model-visible infographic labels from locked source blocks."""
    blocks = {block.id: block for block in parsed.blocks}
    if intent_version == "image_visual_intent.v4":
        refs = fact_bindings.get("item_refs") or []
        title, items = current_list_copy(parsed, fact_bindings)
        source_id = refs[0].partition(":item:")[0]
        if (fact_bindings.get("source_cardinality_changed") or not supports_node_count(len(items))
                or refs != [f"{source_id}:item:{i}" for i in range(len(items))]):
            raise InfographicOverlayError("原文列表项数已变，原配图方案不再覆盖完整列表。可重排配图、上传新图或跳过。")
        return title, items
    title_ref = fact_bindings.get("title_ref")
    title = str(blocks[title_ref].content) if title_ref in blocks else ""
    items: list[str] = []
    for reference in fact_bindings.get("item_refs", []):
        block_id, _, item_part = reference.partition(":item:")
        block = blocks.get(block_id)
        if block is None or not item_part.isdigit() or not isinstance(block.content, list):
            continue
        index = int(item_part)
        if index < len(block.content):
            items.append(str(block.content[index]))
    if not title and fact_bindings.get("item_refs"):
        item_block_id = str(fact_bindings["item_refs"][0]).partition(":item:")[0]
        item_position = next(
            (index for index, block in enumerate(parsed.blocks) if block.id == item_block_id),
            -1,
        )
        for block in reversed(parsed.blocks[:item_position]):
            if block.type == "heading" and block.level != 1:
                title = str(block.content)
                break
    title = title or "关键步骤"  # Original prompt text of an unversioned/v2/v3 request.
    if not supports_node_count(len(items)):
        raise InfographicOverlayError("结构信息图必须绑定 2–5 个原文节点")
    return title, items
