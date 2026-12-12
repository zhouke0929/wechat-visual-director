"""Small lexical helpers shared by manuscript normalization and block parsing."""

from __future__ import annotations

import re


class MarkdownInputError(ValueError):
    pass


_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_TICKS = re.compile(r"`+")
_COMMENT_OR_CODE = re.compile(r"<!--|`+")


def _next_fence(line: str, opened: str) -> str:
    marker = _FENCE.match(line)
    if not marker:
        return opened
    token, tail = marker.groups()
    if opened:
        return "" if token.startswith(opened) and not tail.strip() else opened
    return "" if token[0] == "`" and "`" in tail else token


def fenced_lines(lines: list[str]) -> set[int]:
    indexes = set()
    opened = ""
    for i, line in enumerate(lines):
        inside = bool(opened)
        opened = _next_fence(line, opened)
        if inside or opened:
            indexes.add(i)
    return indexes


def _closing_ticks(line: str) -> dict[int, int]:
    # Only a closing run of the exact same length ends a code span.
    previous: dict[int, int] = {}
    result: dict[int, int] = {}
    for match in _TICKS.finditer(line):
        length = len(match[0])
        if length in previous:
            result[previous[length]] = match.end()
        previous[length] = match.start()
    return result


def mask_inline_code(line: str) -> str:
    if "`" not in line:
        return line
    chars = list(line)
    pos = 0
    for start, end in sorted(_closing_ticks(line).items()):
        if start >= pos:
            chars[start:end] = " " * (end - start)
            pos = end
    return "".join(chars)


def public_markdown(markdown: str) -> str:
    """Drop private notes before title or image lookup. Preserve line numbers."""
    if "<!--" not in markdown:
        return markdown
    opened = ""
    note = None
    lines = markdown.split("\n")
    for i, line in enumerate(lines):
        if note is None:
            inside = bool(opened)
            opened = _next_fence(line, opened)
            if inside or opened or "<!--" not in line:
                continue
        parts = []
        pos = 0
        closing = _closing_ticks(line) if "`" in line else {}
        while True:
            if note is not None:
                close = line.find("-->", pos)
                if close < 0:
                    break
                note = None
                pos = close + 3
            marker = _COMMENT_OR_CODE.search(line, pos)
            if not marker:
                parts.append(line[pos:])
                break
            if marker[0] == "<!--":
                parts.append(line[pos:marker.start()])
                note = i + 1
                pos = marker.end()
            else:
                end = closing.get(marker.start(), marker.end())
                parts.append(line[pos:end])
                pos = end
        lines[i] = "".join(parts)
    if note is not None:
        raise MarkdownInputError(f"第 {note} 行的批注未闭合，请补上 --> 后再导入")
    return "\n".join(lines)


def table_cells(line: str, number: int) -> list[str]:
    """Split only unescaped delimiters outside inline code, including empty edge cells."""
    visible = mask_inline_code(line)
    if not visible.startswith("|") or not visible.endswith("|") or len(line) < 2:
        raise MarkdownInputError(f"第 {number} 行表格缺少首尾竖线，请补齐 |")
    cells = []
    value = []
    pos = 1
    while pos < len(line):
        if visible.startswith("\\|", pos) or visible.startswith("\\\\", pos):
            value.append(line[pos + 1])
            pos += 2
            continue
        if visible[pos] == "|":
            cells.append("".join(value).strip())
            value.clear()
        else:
            value.append(line[pos])
        pos += 1
    if value:
        raise MarkdownInputError(f"第 {number} 行表格缺少结尾竖线，请补齐 |")
    return cells
