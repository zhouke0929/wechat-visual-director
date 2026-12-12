"""Compare adopted body images with the article, not a set of distinct asset URLs."""

from __future__ import annotations

from html.parser import HTMLParser
from typing import Any

from .parser import ParsedArticle


class _BodyFlow(HTMLParser):
    """Recover image instances and surrounding source block IDs before editor hooks are removed."""

    def __init__(self, document: str):
        super().__init__()
        self.events: list[tuple[str, str]] = []
        self.in_body = False
        self.sections: list[str] = []
        self.feed(document)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == "main":
            self.in_body = True
        attributes = dict(attrs)
        if self.in_body and (refs := attributes.get("data-editor-block-ids")):
            self.events.extend((ref, "") for ref in refs.split(","))
        if tag == "section":
            classes = (attributes.get("class") or "").split()
            if "image-slot-anchor" in classes or "source-image-anchor" in classes:
                self.sections.append(attributes.get("id") or "")
            else:
                self.sections.append(self.sections[-1] if self.sections else "")
        if tag == "img":
            src = attributes.get("src") or ""
            # Theme layouts can put several stickers inside the same image frame.
            if src.startswith(("/api/v1/preflight-assets/", "/api/v1/image-candidates/")):
                owner = self.sections[-1] if self.sections and self.in_body else ""
                self.events.append((owner, src))

    def handle_endtag(self, tag):
        if tag == "main":
            self.in_body = False
        if tag == "section" and self.sections:
            self.sections.pop()


def images_match_article(
    document: str, parsed: ParsedArticle, plan: dict[str, Any], sources: dict[str, str],
    *, legacy: bool = False,
) -> bool:
    """Count each adopted slot/reference at its original position, including identical bytes."""
    actual = _BodyFlow(document).events
    if not sources:
        return not any(url for _, url in actual)
    # Older renderers did not attach editor hooks. Still check every image ID,
    # its source, and ordering against other images in these stored artifacts.
    check_blocks = not legacy or any(not url for _, url in actual)
    after: dict[str, list[str]] = {}
    for slot in plan.get("image_slots", []):
        after.setdefault(slot["anchor_block_id"], []).append(slot["image_slot_id"])
    expected = []
    for block in parsed.blocks:
        if block.type == "image_reference":
            if block.id in sources:
                expected.append((block.id, sources[block.id]))
        elif check_blocks and block.type != "thematic_break" and not (block.type == "heading" and block.level == 1):
            expected.append((block.id, ""))
        for slot in after.get(block.id, []):
            if slot in sources:
                expected.append((slot, sources[slot]))
    return actual == expected and len(sources) == sum(bool(url) for _, url in expected)
