"""Private lexical suggestions only. Never call these helpers to validate or compile a host choice."""
from __future__ import annotations

import re

from .editorial_brief import is_component_heading


CONCEPT_HEADING_RE = re.compile(r"什么是|核心概念|概念解释|概念定义|定义[：:]?")
NON_CONCEPT_HEADING_RE = re.compile(
    r"核心功能|功能[一二三四五六七八九十百0-9]+|痛点|信号|步骤|"
    r"第[一二三四五六七八九十百0-9]+步|答案|我们能帮|优势|下一步|行动清单|"
    r"怎么(?:做|操作|使用)|如何(?:操作|使用)|^\s*[一二三四五六七八九十百0-9]+[.、)]"
)
CONCEPT_DEFINITION_RE = re.compile(r"是指|指的是|本质上是|定义为|可以理解为")
COMPARISON_SIDE_RE = re.compile(
    r"^(?:盲目|完全|一方面|另一方面|过去|现在|改革前|改革后|传统|新方式|"
    r"优点|缺点|优势|不足|错误做法|正确做法)"
)
READER_QUESTION_START_RE = re.compile(
    r"^(?:为什么|为何|怎么|怎样|如何|是否|能否|可否|何时|哪里|谁|什么是|有什么)"
)
COLON_HEADING_RE = re.compile(r"^[^：:\n]{1,28}[：:][^：:\n]{2,}$")


def is_reader_question_heading(heading: str) -> bool:
    """Return whether a subheading is genuinely asking the reader a question.

    An interrogative word appearing inside a declarative analytical title is
    insufficient.  For example, “美妆与餐饮：测试感官体验如何转化为用户语言”
    names an industry-analysis dimension; it is not an isolated FAQ merely
    because it contains “如何”.
    """
    compact = re.sub(r"\s+", "", heading).strip()
    if not compact:
        return False
    if compact.endswith(("？", "?")):
        return True
    if READER_QUESTION_START_RE.match(compact):
        return True
    if "：" in compact or ":" in compact:
        suffix = re.split(r"[：:]", compact, maxsplit=1)[1]
        return bool(READER_QUESTION_START_RE.match(suffix))
    return False


def is_parallel_analysis_heading(block_id: str, blocks: dict[str, object]) -> bool:
    """Protect colon-led sibling analysis headings from isolated card styling.

    Repeated H3/H4 headings such as “行业 A：验证假设” and “行业 B：验证假设”
    express a parallel article skeleton.  Turning only one item into a question
    card breaks that hierarchy.  An explicit question mark still wins, because
    it signals that the author intentionally wrote a reader-facing question.
    """
    ordered = list(blocks.values())
    position = next((index for index, block in enumerate(ordered) if block.id == block_id), None)
    if position is None:
        return False
    block = ordered[position]
    if not is_component_heading(block):
        return False
    heading = str(block.content).strip()
    if heading.endswith(("？", "?")) or not COLON_HEADING_RE.fullmatch(heading):
        return False

    level = int(block.level or 0)
    parent_position = -1
    parent_level = 0
    for index in range(position - 1, -1, -1):
        candidate = ordered[index]
        if candidate.type == "heading" and 0 < int(candidate.level or 0) < level:
            parent_position = index
            parent_level = int(candidate.level or 0)
            break

    end = len(ordered)
    for index in range(position + 1, len(ordered)):
        candidate = ordered[index]
        if candidate.type == "heading" and int(candidate.level or 0) <= parent_level:
            end = index
            break

    siblings = [
        candidate
        for candidate in ordered[parent_position + 1 : end]
        if candidate.type == "heading" and int(candidate.level or 0) == level
    ]
    colon_siblings = [
        candidate
        for candidate in siblings
        if COLON_HEADING_RE.fullmatch(str(candidate.content).strip())
        and not str(candidate.content).strip().endswith(("？", "?"))
    ]
    return len(colon_siblings) >= 2


def is_concept_pair(heading: str, paragraph: str, *, allow_implicit: bool = True) -> bool:
    """Return whether an adjacent H3+ pair expresses a concept definition.

    Operational headings such as “核心功能五” must remain article structure,
    even if their paragraph contains a generic phrase such as “核心是”.
    """
    if CONCEPT_HEADING_RE.search(heading):
        return True
    if NON_CONCEPT_HEADING_RE.search(heading):
        return False
    if CONCEPT_DEFINITION_RE.search(paragraph):
        return True
    if not allow_implicit:
        return False

    # Short noun phrases can corroborate a glossary series. A colon-led
    # scene heading + prose is not by itself a term/definition relationship.
    compact_heading = re.sub(r"\s+", "", heading)
    compact_paragraph = re.sub(r"\s+", "", paragraph)
    return (
        2 <= len(compact_heading) <= 18
        and 20 <= len(compact_paragraph) <= 220
        and not COLON_HEADING_RE.fullmatch(compact_heading)
        and not re.search(r"[？?]$", compact_heading)
    )


def _concept_pair_runs(
    source_block_ids: list[str],
    blocks: dict[str, object],
    *,
    require_concept_semantics: bool = False,
) -> list[list[tuple[object, object]]]:
    """Return every run of adjacent H3+ concept-definition pairs."""
    requested = set(source_block_ids)
    ordered = list(blocks.values())
    runs: list[list[tuple[object, object]]] = []
    current: list[tuple[object, object]] = []
    current_parent: str | None = None
    parent_heading: str | None = None
    last_paragraph_index: int | None = None
    for index, block in enumerate(ordered[:-1]):
        if block.type == "heading" and (block.level or 0) <= 2:
            parent_heading = block.id
        following = ordered[index + 1]
        is_pair = (
            block.id in requested
            and following.id in requested
            and is_component_heading(block)
            and following.type == "paragraph"
            and (
                not require_concept_semantics
                or is_concept_pair(str(block.content), str(following.content))
            )
        )
        if not is_pair:
            continue
        continues_run = (
            current
            and current_parent == parent_heading
            and last_paragraph_index is not None
            and index == last_paragraph_index + 1
        )
        if not continues_run:
            if current:
                runs.append(current)
            current = []
            current_parent = parent_heading
        current.append((block, following))
        last_paragraph_index = index + 1
    if current:
        runs.append(current)
    return runs


def adjacent_concept_pairs(
    source_block_ids: list[str],
    blocks: dict[str, object],
    *,
    require_concept_semantics: bool = False,
) -> list[tuple[object, object]]:
    """Return the longest run of adjacent H3+ concept-definition pairs.

    The adjacency check is performed against the complete article order, not a
    filtered source list. This prevents a broad model reference from silently
    pairing an H2 with an unrelated later paragraph. A run may contain two to
    four sibling terms under the same protected H2; intervening prose breaks
    the run instead of being swallowed into the component.
    """
    runs = _concept_pair_runs(
        source_block_ids,
        blocks,
        require_concept_semantics=require_concept_semantics,
    )
    if not runs:
        return []
    return max(runs, key=len)[:4]


def adjacent_comparison_pair(
    source_block_ids: list[str],
    blocks: dict[str, object],
) -> tuple[object, object] | None:
    """Return two adjacent, explicitly contrasted source paragraphs.

    H1/H2 may provide semantic context but are never consumed. The returned
    pair must be verbatim neighbouring paragraphs, preventing the model from
    inventing or joining unrelated claims into a comparison component.
    """
    requested = set(source_block_ids)
    ordered = list(blocks.values())
    for index, block in enumerate(ordered[:-1]):
        following = ordered[index + 1]
        if not (
            block.id in requested
            and following.id in requested
            and block.type == "paragraph"
            and following.type == "paragraph"
        ):
            continue
        left = str(block.content).strip()
        right = str(following.content).strip()
        explicit_sides = bool(
            COMPARISON_SIDE_RE.search(left)
            and COMPARISON_SIDE_RE.search(right)
        )
        if explicit_sides:
            return block, following
    return None
