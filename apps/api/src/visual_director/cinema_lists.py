"""Film-program artwork for bound list fields, independent of article planning."""
from __future__ import annotations

from collections.abc import Callable

from .component_presentation import ComponentRecipe


def render_storyboard(
    role: str, label: str, ordered: bool | None, palette: dict[str, str], recipe: ComponentRecipe,
    rows: list[tuple[int, str, str]], paragraph: Callable[[str, str, str], str], *,
    heading: str, clapper: str,
) -> str:
    """Only foundation lists supply ordered; a slot can carry the same role name."""
    plum, coral, gold = palette["primary"], palette["accent"], palette["secondary"]
    text = recipe.field_css(f'color:{palette["ink"]};', "item") + "line-height:1.75;vertical-align:top;"

    def wrap(body: str, style: str) -> str:
        return (
            f'<section data-list-role="{role}" data-theme-grammar="storyboard-track" '
            f'style="margin:32px 0;{style}">{body}</section>'
        )

    def title(prefix: str = "", *, gap: int = 11) -> str:
        content = (
            f'<span style="font:700 10px Georgia;letter-spacing:.14em;">{prefix}</span> ／ {label}'
            if prefix else heading
        )
        if not content:
            return ""
        return (
            f'<p data-theme-static="true" style="margin:0 0 {gap}px;color:{plum};font-size:11px;'
            f'line-height:1.5;font-weight:700;letter-spacing:.09em;">{content}</p>'
        )

    def item(attrs: str, style: str, body: str) -> str:
        if not attrs and ordered is None:
            attrs = ' data-theme-field="items"'
        return paragraph(attrs, style, body)

    def line(
        attrs: str, body: str, marker: str, width: int, *, row_css: str, mark_css: str, body_css: str = "",
    ) -> str:
        style = f"box-sizing:border-box;display:inline-block;width:{100-width}%;margin:0;{text}{body_css}"
        return (
            f'<section style="white-space:normal;{row_css}">'
            f'<span data-theme-static="true" style="display:inline-block;box-sizing:border-box;'
            f'width:{width}%;vertical-align:top;white-space:nowrap;{mark_css}">{marker}</span>'
            + item(attrs, style, body) + "</section>"
        )

    def separator(index: int) -> str:
        return "border-top:1px dashed #D4C7CC;" if index > 1 else ""

    if ordered:
        body = "".join(
            line(attrs, value, f'<span style="display:inline-block;font:700 16px/24px Georgia;color:{plum};">{i:02}</span>',
                 13, row_css="padding:10px 0;" + separator(i), mark_css="text-align:center;",
                 body_css=f"border-left:2px solid {coral};padding:0 0 0 12px;")
            for i, attrs, value in rows
        )
        return wrap(title() + body, f"border-top:3px solid {plum};border-bottom:1px solid {plum};")

    if ordered is False and role != "action_checklist":
        frame = (
            f'<span style="display:inline-block;width:16px;height:11px;border:2px solid {plum};'
            f'border-radius:2px;background-color:{palette["secondary_pale"]};transform:rotate(-6deg);"></span>'
        )
        body = "".join(
            line(attrs, value, frame, 10, row_css="margin:0 0 10px;", mark_css="padding-top:6px;line-height:0;")
            for _, attrs, value in rows
        )
        return wrap(title() + body, "")

    if role == "numbered_insight":
        # The proofing viewport scales explicit font-size declarations.
        body = "".join(
            line(attrs, value, f'<span style="display:inline-block;font-weight:700;font-size:19px;'
                 f'line-height:24px;font-family:Georgia;color:{plum};'
                 f'border-bottom:3px solid {gold};padding:0 2px;">{i:02}</span>',
                 14, row_css="margin:13px 0 0;", mark_css="text-align:left;")
            for i, attrs, value in rows
        )
        return wrap(title("SCENE NOTES") + body, f"border-top:4px solid {plum};padding:12px 0 0;")

    if role == "logic_path":
        body = "".join(
            line(attrs, value, f'<span style="display:inline-block;font:700 12px/24px Georgia;color:{plum};">{i:02}:00</span>',
                 18, row_css=f"margin:0 0 10px;padding-left:{0 if i % 2 else 6}%;", mark_css="padding:8px 0;",
                 body_css=f"padding:8px 8px 10px 12px;border-left:2px solid {coral};border-bottom:1px dashed {plum};")
            for i, attrs, value in rows
        )
        return wrap(clapper + title("SCENE NOTES") + body, f"padding:13px 0 1px;border-top:4px solid {plum};")

    if role == "action_checklist":
        stripes = "".join(
            f'<span style="display:inline-block;background-color:{color};height:7px;width:11px;'
            'margin-right:5px;transform:skewX(-28deg);"></span>'
            for color in (plum, gold, plum, gold, plum)
        )
        slate = f'<section style="line-height:0;margin:0 0 10px;padding:0 3px;">{stripes}</section>'
        box = (
            '<span style="display:inline-block;box-sizing:border-box;width:14px;height:14px;'
            f'border:1.5px solid {plum};border-radius:3px;"></span>'
        )
        body = "".join(
            line(attrs, value, box, 10, row_css="padding:8px 0;" + separator(i),
                 mark_css="line-height:0;padding-top:5px;")
            for i, attrs, value in rows
        )
        return wrap(slate + title("SHOT LIST", gap=2) + body, f"padding:0 0 3px;border-bottom:2px solid {plum};")

    if role != "section_summary":
        raise ValueError(f"Unsupported storyboard role: {role}")
    body = "".join(item(attrs, "margin:4px 0;" + text, value) for _, attrs, value in rows)
    dots = "".join(
        f'<span style="display:inline-block;width:6px;height:6px;border-radius:50%;background-color:{color};margin-left:6px;"></span>'
        for color in (gold, coral, plum)
    )
    end = f'<section style="margin:9px 0 0;text-align:right;line-height:0;">{dots}</section>'
    return wrap(
        title("END NOTES") + body + end,
        f'padding:14px 16px 12px;background-color:{palette["surface"]};border:1px dashed {plum};border-radius:2px 20px 2px 20px;',
    )
