from __future__ import annotations

import html
from typing import Any

from .component_presentation import resolve_component_recipe
from .generated_theme import generated_inline_emphasis_style
from .render_pilot import current_theme_styles_enabled
from .source_inline import STRONG_RE
from .theme_extensions import extended_inline_emphasis_style


def _inline(value: str) -> str:
    escaped = html.escape(value)
    escaped = STRONG_RE.sub(r"<strong>\1</strong>", escaped)
    return escaped.replace("\n", "<br>")


def story_emphasis_style(
    palette: dict[str, str], accent: str, *, paragraph_config: dict[str, Any] | None = None,
) -> str:
    # Quotes, leads and lists share the paper underline, not the paragraph ink.
    ink = palette.get("accent", accent)
    if paragraph_config and current_theme_styles_enabled():
        ink = resolve_component_recipe(paragraph_config, "paragraph").emphasis_ink or ink
    return (
        f"padding:1px 4px;border-bottom:7px solid {palette.get('secondary_pale', '#FBF2D8')};"
        f"color:{ink};font-weight:800;"
    )


def _body_inline(value: str, config: dict[str, Any], *, paragraph: bool = False) -> str:
    escaped = html.escape(value)
    palette = config.get("palette", {})
    accent = config["accent"]
    heading_variant = config.get("heading_variant")
    generated_style = generated_inline_emphasis_style(config)
    extended_style = extended_inline_emphasis_style(config)
    if generated_style is not None:
        style = generated_style
    elif extended_style is not None:
        style = extended_style
    elif heading_variant == "botanical_section":
        style = (
            f"padding:0 3px;border-bottom:5px solid {palette.get('accent', accent)};"
            f"color:{palette.get('primary', accent)};font-weight:800;"
        )
    elif heading_variant == "story_chapter":
        style = story_emphasis_style(palette, accent, paragraph_config=config if paragraph else None)
    elif heading_variant == "masthead_section":
        style = (
            f"border-bottom:5px solid {palette.get('accent', accent)};"
            f"color:{palette.get('primary', '#202B33')};font-weight:850;"
        )
    elif heading_variant == "indexed_column":
        style = (
            f"padding:1px 3px;border-bottom:2px solid {palette.get('primary', accent)};"
            f"color:{palette.get('primary', accent)};font-weight:800;"
        )
    elif heading_variant == "sticker_section":
        style = (
            f"padding:1px 4px;border-bottom:7px solid {palette.get('secondary_pale', '#FFF6D9')};"
            f"color:{palette.get('primary', accent)};font-weight:850;"
        )
    elif heading_variant == "signal_section":
        style = (
            f"padding:1px 4px;border-bottom:6px solid {palette.get('secondary_pale', '#EAF9F6')};"
            f"color:{palette.get('primary', accent)};font-weight:820;"
        )
    else:
        style = f"color:{accent};font-weight:800;"
    escaped = STRONG_RE.sub(
        lambda match: f'<strong data-content-role="inline-emphasis" style="{style}">{match.group(1)}</strong>',
        escaped,
    )
    return escaped.replace("\n", "<br>")
