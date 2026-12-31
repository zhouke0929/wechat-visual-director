"""Scan new imports without mistaking a path parenthesis or a code example for markup."""

from __future__ import annotations

import re

from .markdown_syntax import fenced_lines, mask_inline_code


_ALT = re.compile(r"!\[([^\]]*)\]\(")
_IMAGE_START = re.compile(r"(?<!\\)!\[|<img\b", re.I)
_REFERENCE = re.compile(r"(?<!\\)!\[([^\]]*)\]\[([^\]]*)\]")
_DEFINITION = re.compile(r"^\s{0,3}\[([^\]]+)]:\s+(.+)$")
_TITLE = re.compile(r"""(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')\s*(?=\))""")
_LINK_LABEL = re.compile(r"(?<![!\\])\[([^\]]+)\](?![(:])")
_NON_PARAGRAPH = re.compile(r"^\s*(?:[#>|]|[-*+]\s|\d+[.)、]\s)|^ {4}|^\t")


def _image_at(line: str, start: int) -> tuple[int, str, str] | None:
    match = _ALT.match(line, start)
    if not match:
        return None
    destination = _destination_at(line, match.end())
    if not destination:
        return None
    end, title, source = destination
    return end, match[1].strip() or title, source


def _destination_at(line: str, start: int) -> tuple[int, str, str] | None:
    """Scan from just after '(' through the matching ')' without resolving the path."""
    depth = 1
    index = start
    title = ""
    source_end = None
    while index < len(line):
        char = line[index]
        if char == "\\":
            index += 2
            continue
        if char in "\"'" and depth == 1 and line[index - 1].isspace():
            suffix = _TITLE.match(line, index)
            if suffix:
                title = suffix[1] or suffix[2] or ""
                source_end = index
                index = suffix.end()
                continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                source = line[start:source_end or index].strip()
                if source.startswith("<") and source.endswith(">"):
                    source = source[1:-1].strip()
                if not source or "![" in source:
                    return None
                return index + 1, title.strip(), re.sub(r"\\([()])", r"\1", source)
        index += 1
    return None


def standalone_image(stripped: str) -> tuple[str, str] | None:
    image = _image_at(stripped, 0)
    return image[1:] if image and image[0] == len(stripped) else None


def _local_path(source: str) -> bool:
    path = source.replace("\\", "/")
    if re.match(r"^[a-zA-Z]:/", path):
        path = path[2:]
    return not path.startswith("//") and not re.search(r'[:?#<>"|\x00-\x1f]', path)


def standalone_video_poster(line: str) -> tuple[str, str] | None:
    """Only [![caption](poster)](local.mp4) on its own line, never a video file lookup."""
    stripped = line.strip()
    if not stripped.startswith("[![") or _NON_PARAGRAPH.match(line):
        return None
    image = _image_at(stripped, 1)
    if not image or not stripped.startswith("](", image[0]):
        return None
    target = _destination_at(stripped, image[0] + 2)
    if not target or target[0] != len(stripped):
        return None
    _, alt, poster = image
    video = target[2]
    if not _local_path(video) or not _local_path(poster) or not re.search(r"[^/\\]\.mp4$", video, re.I):
        return None
    if not re.search(r"[^/\\]\.(?:jpe?g|png|webp|gif)$", poster, re.I):
        return None
    # Keep format names in prose ("从 .mp4 转成 .gif"), not filenames or
    # paths. A Chinese suffix after a filename isn't a regex word boundary.
    if re.search(r"^(?:/|\.\.?/)|\\|://|[^\s./]\.(?:mp4|jpe?g|png|webp|gif)(?![a-z0-9])", alt, re.I):
        alt = ""
    return alt, poster


def contains_unbound_image(content: object) -> bool:
    """Images left in a list, table, quote, heading or malformed prose cannot be delivered."""
    if isinstance(content, list):
        return any(contains_unbound_image(item) for item in content)
    if not isinstance(content, str) or ("![" not in content and "<" not in content):
        return False
    lines = content.splitlines()
    code = fenced_lines(lines)
    return any(index not in code and _IMAGE_START.search(mask_inline_code(line))
               for index, line in enumerate(lines))


def promote_paragraph_images(markdown: str, *, line_numbers: list[int] | None = None) -> tuple[str, int]:
    """Only new imports may split paragraphs; persisted block IDs must stay stable."""
    prefix = ""
    if markdown.startswith("---\n"):
        closing = markdown.find("\n---\n", 4)
        if closing < 0:
            return markdown, 0
        prefix, markdown = markdown[:closing + 5], markdown[closing + 5:]
    lines = markdown.split("\n")
    code = fenced_lines(lines)
    prose = []
    definitions: dict[str, tuple[int, str]] = {}
    for index, line in enumerate(lines):
        if index in code or _NON_PARAGRAPH.match(line):
            continue
        definition = _DEFINITION.fullmatch(line)
        if definition:
            definitions.setdefault(" ".join(definition[1].split()).casefold(), (index, definition[2]))
        elif "![" in line and not standalone_image(line.strip()):
            prose.append(index)

    promoted = 0
    used: set[int] = set()
    # A definition shared with a text link cannot simply be erased or shown
    # as a local path. Leave that image intact for the Agent to disambiguate.
    shared = {
        " ".join(match[1].split()).casefold()
        for index, line in enumerate(lines) if definitions and index not in code and "[" in line
        for match in _LINK_LABEL.finditer(_REFERENCE.sub("", mask_inline_code(line)))
    }
    for index in prose:
        line = lines[index]
        visible = mask_inline_code(line)
        # Splitting an earlier inline image must not turn a following linked
        # image into a standalone video poster. Leave ambiguous lines intact.
        if "[![" in visible and ".mp4" in visible.lower():
            continue
        chunks = []
        cursor = 0
        while match := _IMAGE_START.search(visible, cursor):
            start = match.start()
            image = _image_at(line, start)
            if image:
                end = image[0]
                markup = line[start:end]
            elif reference := _REFERENCE.match(line, start):
                key = " ".join((reference[2] or reference[1]).split()).casefold()
                if key not in definitions or key in shared:
                    break
                number, source = definitions[key]
                markup = f"![{reference[1]}]({source})"
                if not standalone_image(markup):
                    break
                used.add(number)
                end = reference.end()
            else:
                # Leave ambiguous spans intact so preflight can identify the block.
                break
            if start and line[start - 1] == "[" and line.startswith(("](", "]["), end):
                break
            chunks.extend((line[cursor:start], "\n\n", markup, "\n\n"))
            cursor = end
            promoted += 1
        lines[index] = "".join(chunks) + line[cursor:]
    for index in used:
        lines[index] = ""
    if promoted and line_numbers is not None:
        # Report subsequent parse errors against the uploaded file, not the
        # extra lines we introduced when separating prose and images.
        first = prefix.count("\n") + 1
        line_numbers.extend(range(1, first))
        for number, line in enumerate(lines, first):
            line_numbers.extend([number] * (line.count("\n") + 1))
    return prefix + "\n".join(lines), promoted
