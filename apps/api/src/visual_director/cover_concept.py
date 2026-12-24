"""An optional, source-bound editorial decision, independent of body image slots."""
from collections.abc import Iterator

from pydantic import BaseModel, ConfigDict, Field

from .brief_errors import BriefDecisionError
from .parser import ContentBlock, ParsedArticle
from .source_inline import unformat_emphasis, visible_evidence_parts


TITLE_THEME_FALLBACK = "title_theme_fallback"


class CoverSourceRef(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    block_id: str = Field(pattern=r"^block-\d{3,}$")
    quote: str = Field(min_length=1, max_length=160, description="该块中一段连续原文，仅供本地核对。")


class CoverConcept(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    scene: str = Field(min_length=1, max_length=120, description="一幅无字也能画出来的具体场景，不复述标题，不指定主题画风。")
    source_refs: list[CoverSourceRef] = Field(min_length=1, max_length=3)


def _source_fragments(block: ContentBlock) -> Iterator[str]:
    # Never bind across different list items/table cells or to a screenshot's file path.
    if block.type == "image_reference":
        yield block.content.get("alt", "")
    elif block.type == "table":
        for row in block.content:
            yield from row
    elif isinstance(block.content, list):
        yield from block.content
    elif isinstance(block.content, str) and block.type != "thematic_break":
        yield block.content


def validate_cover_concept(concept: CoverConcept, parsed: ParsedArticle) -> None:
    """Check the host's evidence without choosing a finding or writing a scene for it."""
    blocks = {block.id: block for block in parsed.blocks}
    for index, ref in enumerate(concept.source_refs):
        path = f"cover_concept.source_refs[{index}]"
        block = blocks.get(ref.block_id)
        if block is None:
            raise BriefDecisionError(path + ".block_id", "封面构思引用的原文块不存在，请选择本稿中的依据。")
        # Older/Markdown-aware hosts may quote the author's emphasis literally.
        # Preserve the original excerpt for audit; compare only its visible text.
        excerpt = unformat_emphasis(ref.quote)
        if not excerpt.strip() or not any(
            ref.quote in part or excerpt in part
            for text in _source_fragments(block) for part in visible_evidence_parts(text)
        ):
            raise BriefDecisionError(path + ".quote", "摘录必须是对应原文块中的连续文字；不可拼接、改写或引用文件路径。")
