from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any

import yaml

from .markdown_images import standalone_image, standalone_video_poster
from .markdown_syntax import MarkdownInputError, fenced_lines, mask_inline_code, public_markdown, table_cells
from .step_content import explicit_step_title


SOURCE_PARSER_VERSION = 4


@dataclass(frozen=True)
class ContentBlock:
    id: str
    type: str
    content: Any
    level: int | None = None


@dataclass(frozen=True)
class ParsedArticle:
    title: str
    title_source: str
    frontmatter: dict[str, Any]
    body: str
    blocks: list[ContentBlock]
    section_count: int
    image_reference_count: int
    source_hash: str


HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
UNORDERED_RE = re.compile(r"^\s*[-*+]\s+(.+)$")
ORDERED_RE = re.compile(r"^\s*\d+[.)、]\s+(.+)$")
DECORATIVE_BULLET_RE = re.compile(
    r"^\s*(?:🟥|🟦|🟧|🟩|🟨|💡|✅|❌|🔹|🔸|⚠️?)\s*(.+)$"
)
IMAGE_LINE_RE = re.compile(r'^!\[([^\]]*)]\(([^)]+)\)\s*$')
HORIZONTAL_RULE_RE = re.compile(r"^(?:-{3,}|\*{3,}|_{3,})$")
SOURCE_PREFIX_RE = re.compile(
    r"^(?:[📊📚🔗]\s*)?(?:\*\*)?"
    r"(?:(?:数据|资料|规则|政策|核验|信息|参考|可靠)\s*)?来源(?:说明)?\s*[:：]",
    flags=re.IGNORECASE,
)
REFERENCE_HEADING_RE = re.compile(
    r"^(?:可靠来源|参考来源|资料来源|数据来源|信息来源|政策来源|规则来源|来源说明|参考资料|参考文献|来源)$",
    flags=re.IGNORECASE,
)
REFERENCE_ITEM_RE = re.compile(r"^(?:\[[^\]]+\]\(https?://[^)]+\)|https?://\S+)$", flags=re.IGNORECASE)


def _is_source_text(value: str) -> bool:
    return bool(SOURCE_PREFIX_RE.match(value.strip()))


def _is_reference_list(blocks: list[ContentBlock], items: list[str], *, legacy_semantics: bool) -> bool:
    """Only an explicit source heading identifies citations in new manuscripts."""
    previous = blocks[-1] if blocks else None
    under_reference_heading = bool(
        previous
        and previous.type == "heading"
        and REFERENCE_HEADING_RE.fullmatch(str(previous.content).strip())
    )
    return under_reference_heading or (legacy_semantics and bool(items)
                                      and all(REFERENCE_ITEM_RE.fullmatch(item.strip()) for item in items))


def _ordered_step_continuation(
    first: str, following: str, content_column: int, *, current: bool,
) -> tuple[str, str] | None:
    """Recognize a marked hard break and one aligned prose continuation."""
    head = first.rstrip(" \t")
    if head.endswith("\\"):
        head = head[:-1].rstrip(" \t")
    elif len(first) - len(first.rstrip(" ")) < 2:
        return None
    if not explicit_step_title(head) or not following.startswith(" " * content_column):
        return None
    detail = following.strip()
    if (
        not detail
        or detail.startswith(("#", ">", "|", "<", "```", "~~~"))
        or ORDERED_RE.match(detail)
        or UNORDERED_RE.match(detail)
        or HORIZONTAL_RULE_RE.fullmatch(detail)
        or (standalone_image(detail) if current else IMAGE_LINE_RE.fullmatch(detail))
    ):
        return None
    return head, detail


def _split_frontmatter(markdown: str) -> tuple[dict[str, Any], str]:
    normalized = markdown.replace("\r\n", "\n").lstrip("\ufeff")
    if not normalized.startswith("---\n"):
        return {}, normalized
    closing = normalized.find("\n---\n", 4)
    if closing == -1:
        raise MarkdownInputError("frontmatter 缺少结束分隔符 ---")
    raw = normalized[4:closing]
    try:
        data = yaml.safe_load(raw) or {}
    except yaml.YAMLError as exc:
        raise MarkdownInputError(f"frontmatter 不是有效 YAML：{exc}") from exc
    if not isinstance(data, dict):
        raise MarkdownInputError("frontmatter 必须是键值对象")
    return data, normalized[closing + 5 :]


def _flush_paragraph(blocks: list[ContentBlock], buffer: list[str]) -> None:
    if not buffer:
        return
    content = "\n".join(buffer).strip()
    if content:
        block_type = "source" if _is_source_text(content) else "paragraph"
        blocks.append(ContentBlock(id=f"block-{len(blocks) + 1:03d}", type=block_type, content=content))
    buffer.clear()


def parse_markdown(
    markdown: str, title_override: str | None = None, *,
    legacy_semantics: bool = False, source_parser_version: int = SOURCE_PARSER_VERSION,
    line_numbers: list[int] | None = None,
) -> ParsedArticle:
    if not markdown.strip():
        raise MarkdownInputError("Markdown 文件为空")

    # Block IDs are positional. Never regroup existing plans when reopening a task.
    legacy_semantics = legacy_semantics or source_parser_version < 2
    current = not legacy_semantics and source_parser_version >= 3
    source = markdown.replace("\r\n", "\n").lstrip("\ufeff")
    if current:
        source = public_markdown(source)
    frontmatter, body = _split_frontmatter(source)
    line_offset = source.count("\n") - body.count("\n")
    lines = body.split("\n") if current else body.splitlines()
    literals = fenced_lines(lines) if current else set()
    h1_match = next((m for i, line in enumerate(lines) if i not in literals
                     and (m := re.match(r"^#\s+(.+?)\s*$", line))), None)
    frontmatter_title = str(frontmatter.get("title", "")).strip()
    override = (title_override or "").strip()
    if override:
        title, title_source = override, "override"
    elif frontmatter_title:
        title, title_source = frontmatter_title, "frontmatter"
    elif h1_match:
        title, title_source = h1_match.group(1).strip(), "first_h1"
    else:
        raise MarkdownInputError("缺少标题：请在 frontmatter 提供 title，或使用一级标题 #")

    blocks: list[ContentBlock] = []
    paragraph: list[str] = []
    cursor = 0

    while cursor < len(lines):
        line = lines[cursor]
        stripped = line.strip()
        if cursor in literals:
            _flush_paragraph(blocks, paragraph)
            start = cursor
            while cursor in literals:
                cursor += 1
            blocks.append(ContentBlock(f"block-{len(blocks) + 1:03d}", "paragraph", "\n".join(lines[start:cursor])))
            continue
        if not stripped or (not current and stripped.startswith("<!--")):
            _flush_paragraph(blocks, paragraph)
            cursor += 1
            continue

        if HORIZONTAL_RULE_RE.fullmatch(stripped):
            _flush_paragraph(blocks, paragraph)
            blocks.append(
                ContentBlock(
                    id=f"block-{len(blocks) + 1:03d}",
                    type="thematic_break",
                    content="---",
                )
            )
            cursor += 1
            continue

        poster = standalone_video_poster(line) if current and source_parser_version >= 4 else None
        if current:
            image_reference = poster or standalone_image(stripped)
        else:
            old_image = IMAGE_LINE_RE.fullmatch(stripped)
            image_reference = old_image.groups() if old_image else None
        if image_reference:
            _flush_paragraph(blocks, paragraph)
            alt, source = (part.strip() for part in image_reference)
            blocks.append(
                ContentBlock(
                    id=f"block-{len(blocks) + 1:03d}",
                    type="image_reference",
                    content={
                        "alt": alt,
                        "source": source,
                        "placeholder": "picsum.photos" in source.lower(),
                        **({"video_poster": True} if poster else {}),
                    },
                )
            )
            cursor += 1
            continue

        heading = HEADING_RE.match(stripped)
        if heading:
            _flush_paragraph(blocks, paragraph)
            blocks.append(
                ContentBlock(
                    id=f"block-{len(blocks) + 1:03d}",
                    type="heading",
                    content=heading.group(2).strip(),
                    level=len(heading.group(1)),
                )
            )
            cursor += 1
            continue

        if stripped.startswith(">"):
            _flush_paragraph(blocks, paragraph)
            quote_lines: list[str] = []
            while cursor < len(lines) and lines[cursor].strip().startswith(">"):
                quote_lines.append(lines[cursor].strip().lstrip("> "))
                cursor += 1
            quote_content = "\n".join(quote_lines)
            block_type = "source" if _is_source_text(quote_content) else "quote"
            blocks.append(ContentBlock(f"block-{len(blocks) + 1:03d}", block_type, quote_content))
            continue

        unordered = UNORDERED_RE.match(line)
        ordered = ORDERED_RE.match(line)
        if unordered or ordered:
            _flush_paragraph(blocks, paragraph)
            ordered_list = bool(ordered)
            items: list[str] = []
            start = cursor
            canonical = True
            while cursor < len(lines):
                candidate = ORDERED_RE.match(lines[cursor]) if ordered_list else UNORDERED_RE.match(lines[cursor])
                if not candidate:
                    break
                raw_item = candidate.group(1)
                if current and ordered_list:
                    prefix = lines[cursor][:candidate.start(1)].strip()
                    number = prefix[:-1]
                    if items and number == "1" and not lines[cursor - 1].strip():
                        break
                    canonical = canonical and number == str(len(items) + 1)
                item = raw_item.strip()
                cursor += 1
                if ordered_list and cursor < len(lines):
                    step = _ordered_step_continuation(raw_item, lines[cursor], candidate.start(1), current=current)
                    if step is not None:
                        item = "\n".join(step)
                        cursor += 1
                items.append(item)
                if current and ordered_list:
                    # Blank lines alone don't restart a numbered sequence.
                    while cursor < len(lines) and not lines[cursor].strip():
                        cursor += 1
            if not canonical:
                # A generated counter would rewrite the author's numbers. Keep
                # the entire group as authored text, without guessing its meaning.
                originals = "\n".join(lines[start:cursor]).strip()
                blocks.append(ContentBlock(f"block-{len(blocks) + 1:03d}", "paragraph", originals))
                continue
            blocks.append(
                ContentBlock(
                    f"block-{len(blocks) + 1:03d}",
                    (
                        "reference_list"
                        if not ordered_list and _is_reference_list(blocks, items, legacy_semantics=legacy_semantics)
                        else "ordered_list" if ordered_list else "unordered_list"
                    ),
                    items,
                )
            )
            continue

        decorative = DECORATIVE_BULLET_RE.match(line)
        next_decorative = (
            DECORATIVE_BULLET_RE.match(lines[cursor + 1])
            if cursor + 1 < len(lines)
            else None
        )
        if decorative and next_decorative:
            _flush_paragraph(blocks, paragraph)
            items: list[str] = []
            while cursor < len(lines):
                candidate = DECORATIVE_BULLET_RE.match(lines[cursor])
                if not candidate:
                    break
                # Adjacent authored markers can delimit a list while carrying
                # meaning of their own (✅ vs ❌). Keep the same block/item IDs.
                items.append(candidate.group(1).strip() if legacy_semantics else lines[cursor].strip())
                cursor += 1
            blocks.append(
                ContentBlock(
                    f"block-{len(blocks) + 1:03d}",
                    "unordered_list",
                    items,
                )
            )
            continue

        if stripped.startswith("|") and stripped.endswith("|"):
            _flush_paragraph(blocks, paragraph)
            rows: list[list[str]] = []
            header_line = cursor
            while cursor < len(lines):
                candidate = lines[cursor].strip()
                if current:
                    if cursor in literals or not re.search(r"(?<!\\)\|", mask_inline_code(candidate)):
                        break
                    number = line_offset + cursor + 1
                    if line_numbers:
                        number = line_numbers[number - 1]
                    cells = table_cells(candidate, number)
                    if rows and len(cells) != len(rows[0]):
                        raise MarkdownInputError(
                            f"第 {number} 行表格有 {len(cells)} 列，表头有 {len(rows[0])} 列，"
                            "请补齐单元格或将内容中的竖线写成 \\|"
                        )
                else:
                    if not (candidate.startswith("|") and candidate.endswith("|")):
                        break
                    cells = [cell.strip() for cell in candidate[1:-1].split("|")]
                separator = all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells)
                if not separator or (current and cursor != header_line + 1):
                    rows.append(cells)
                cursor += 1
            if rows:
                blocks.append(ContentBlock(f"block-{len(blocks) + 1:03d}", "table", rows))
            continue

        paragraph.append(stripped)
        cursor += 1

    _flush_paragraph(blocks, paragraph)
    section_count = sum(1 for block in blocks if block.type == "heading" and (block.level or 0) >= 2)
    image_count = sum(block.type == "image_reference" for block in blocks)
    source_hash = hashlib.sha256(markdown.encode("utf-8")).hexdigest()
    return ParsedArticle(
        title=title,
        title_source=title_source,
        frontmatter=frontmatter,
        body=body,
        blocks=blocks,
        section_count=section_count,
        image_reference_count=image_count,
        source_hash=source_hash,
    )


def legacy_notes_affect_output(markdown: str, title: str, source_parser_version: int) -> bool:
    """Detect affected legacy manuscripts without migrating positional edits or plans."""
    if source_parser_version >= 3 or "<!--" not in markdown:
        return False
    try:
        public = public_markdown(markdown)
        if public == markdown:
            return False
        # Compare like with like: v3 list/table changes are unrelated to notes.
        original = parse_markdown(markdown, title, source_parser_version=source_parser_version)
        cleaned = parse_markdown(public, title, source_parser_version=source_parser_version)
        return original.blocks != cleaned.blocks or original.frontmatter != cleaned.frontmatter
    except MarkdownInputError:
        return True


def classify_article(parsed: ParsedArticle, requested_type: str | None = None) -> str:
    allowed = {"data_policy", "viewpoint_trend", "tutorial_steps", "lively_growth"}
    if requested_type in allowed:
        return requested_type
    frontmatter_type = str(parsed.frontmatter.get("article_type", ""))
    if frontmatter_type in allowed:
        return frontmatter_type

    corpus = f"{parsed.title}\n{parsed.body}"
    scores = {
        "data_policy": sum(
            corpus.count(word)
            for word in ("数据", "政策", "规则", "指标", "报告", "调研", "统计", "监管", "标准", "官方", "成本", "增速")
        ),
        "tutorial_steps": sum(
            corpus.count(word)
            for word in ("步骤", "第一步", "第二步", "如何", "教程", "清单", "操作", "方法", "流程", "指南", "实操", "配置")
        ),
        "lively_growth": sum(
            corpus.count(word)
            for word in ("故事", "案例", "人物", "经历", "现场", "访谈", "品牌", "体验", "活动", "成长", "实践")
        ),
        "viewpoint_trend": sum(
            corpus.count(word)
            for word in ("趋势", "观点", "意味着", "时代", "为什么", "变化", "行业", "未来", "判断", "观察", "争议")
        ),
    }
    return max(scores, key=scores.get) if max(scores.values()) > 0 else "viewpoint_trend"
