"""Literal inline syntax shared by source projections; no editorial interpretation."""
import re


STRONG_RE = re.compile(r"\*\*(.+?)\*\*")
# Evidence may span a link label and its surrounding prose, never the target.
_LINK_START_RE = re.compile(r"\[([^\[\]\n]+)]\(")
_BARE_URL_RE = re.compile(r"https?://[^\s<>，。；！？、]+", re.IGNORECASE)


def visible_evidence_parts(text: str) -> list[str]:
    """Unlike deleting URLs, splitting never joins their unrelated neighbours."""
    chunks = []
    start = 0
    while match := _LINK_START_RE.search(text, start):
        chunks.append(text[start:match.start()])
        # A URL may itself contain balanced parentheses.
        depth, end = 1, match.end()
        while end < len(text) and depth:
            if text[end] == "(":
                depth += 1
            elif text[end] == ")":
                depth -= 1
            end += 1
        if depth:
            start = match.start()
            break
        chunks.append(match[1])
        start = end
    chunks.append(text[start:])
    return _BARE_URL_RE.split(STRONG_RE.sub(r"\1", "".join(chunks)))
