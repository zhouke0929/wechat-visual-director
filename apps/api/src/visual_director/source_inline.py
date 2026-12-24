"""Small, line-local Markdown subset shared by rendering and source evidence."""
import html
import re
from urllib.parse import urlsplit

from .markdown_syntax import fenced_lines, mask_inline_code


_BARE_URL_RE = re.compile(r"https?://[^\s<>，。；！？、]+", re.IGNORECASE)
_MARKER = r"\\[\\*]|\*+|(?i:https?://[^\s<>，。；！？、\[\]]+)"
_EMPHASIS = re.compile(_MARKER)
_INLINE = re.compile(_MARKER + r"|(?<![!\\])\[([^\[\]\n]+)]\(")
_UNSAFE_URL = re.compile(r"""[\s\x00-\x1f\x7f-\x9f<>"'\\`\u202a-\u202e\u2066-\u2069]""")
_AUTHORITY = re.compile(r"(?:[\w.-]+|\[[0-9a-fA-F:.]+\])(?::[0-9]{1,5})?")
_PAIRS = {
    "*": ("<em>", "</em>"),
    "**": ("<strong>", "</strong>"),
    # Editing a bold link label can leave italic text inside the existing bold.
    "***": ("<strong><em>", "</em></strong>"),
}


def safe_http_target(url: str) -> bool:
    """Never resolve, decode or fetch an author-supplied link."""
    if not url.lower().startswith(("http://", "https://")) or _UNSAFE_URL.search(url):
        return False
    try:
        parsed = urlsplit(url)
        return bool(_AUTHORITY.fullmatch(parsed.netloc) and parsed.hostname and parsed.port != 0)
    except ValueError:  # Malformed IPv6 literal or port.
        return False


def _link_end(line: str, start: int) -> int | None:
    depth = 1
    for pos in range(start, len(line)):
        if line[pos] == "(":
            depth += 1
        elif line[pos] == ")":
            depth -= 1
            if not depth:
                return pos
    return None


def _line(line: str, *, markup: bool, links: bool) -> str:
    """Pair markers only within this line or label. Targets are opaque to emphasis."""
    escape = html.escape if markup else str
    if "*" not in line and (not links or "](" not in line):
        return escape(line)
    scan = _INLINE if links else _EMPHASIS
    visible = mask_inline_code(line)
    parts = []
    pending: dict[str, int] = {}
    pos = 0
    while token := scan.search(visible, pos):
        parts.append(escape(line[pos:token.start()]))
        start, pos = token.start(), token.end()
        # Unmatched markers stay literal. On a matching closer, replace the
        # opening marker in place instead of searching generated HTML.
        marker = token[0]
        if marker == "****" and "**" in pending:
            # Adjacent runs (**a****b**) were valid in existing workbench edits.
            marker, pos = "**", start + 2
        if marker.startswith("["):
            end = _link_end(line, pos)
            if end is None:
                pos = start
                break  # No balanced target; do not rescan a malformed tail.
            label, url = line[start + 1:pos - 2], line[pos:end]
            pos = end + 1
            if markup and (not label.strip() or not safe_http_target(url)):
                parts.append(escape(line[start:pos]))
            else:
                text = _line(label, markup=markup, links=False)
                parts.append(
                    f'<a href="{html.escape(url)}" target="_blank" rel="noopener noreferrer" '
                    f'style="color:inherit;text-decoration:underline;">{text}</a>' if markup else text
                )
        elif marker == r"\*":
            parts.append('<span data-inline-literal="*">*</span>' if markup else "*")
        elif marker.lower().startswith(("http://", "https://")):
            # A bare URL may itself be emphasized; leave its closing marker to the scanner.
            for delimiter in ("**", "*"):
                if delimiter in pending and marker.endswith(delimiter):
                    pos -= len(delimiter)
                    break
            parts.append(escape(line[start:pos]))
        elif marker not in _PAIRS or (
            marker == "*" and start and pos < len(line) and line[start - 1].isdigit() and line[pos].isdigit()
        ):
            # Literal dimensions such as 3*4*5 are not emphasis.
            parts.append(escape(marker))
        elif marker in pending and not line[start - 1].isspace():
            opening = pending.pop(marker)
            # A mismatched inner opener cannot close outside this pair.
            pending = {m: i for m, i in pending.items() if i < opening}
            start_tag, end_tag = _PAIRS[marker]
            parts[opening] = start_tag if markup else ""
            if markup:
                parts.append(end_tag)
        else:
            if pos < len(line) and not line[pos].isspace():
                pending[marker] = len(parts)
            parts.append(marker)
    parts.append(escape(line[pos:]))
    return "".join(parts)


def _project(text: str, *, markup: bool, links: bool) -> str:
    lines = text.split("\n")
    code = fenced_lines(lines)
    for index, line in enumerate(lines):
        if index in code:
            lines[index] = html.escape(line) if markup else line
        else:
            lines[index] = _line(line, markup=markup, links=links)
    return ("<br>" if markup else "\n").join(lines)


def render_inline(text: str, *, links: bool = True) -> str:
    return _project(text, markup=True, links=links)


def unformat_emphasis(text: str) -> str:
    return _project(text, markup=False, links=False)


def visible_evidence_parts(text: str) -> list[str]:
    """Unlike deleting URLs, splitting never joins their unrelated neighbours."""
    return _BARE_URL_RE.split(_project(text, markup=False, links=True))
