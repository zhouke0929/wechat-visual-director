"""A newly selected film program must not repaint old stories or other slot variants."""
import json

import pytest
from bs4 import BeautifulSoup

from visual_director import brief_compiler as compiler
from visual_director import official_component_recipes
from visual_director.component_presentation import validate_component_recipes
from visual_director.components import render_component
from visual_director.parser import parse_markdown
from visual_director.preview_profiles import REVIEW_PROFILES, scale_preview_fonts
from visual_director.renderer import render_preview
from visual_director.theme_fixture_plan import fixture_plan


THEME = "cinematic_story"


@pytest.mark.parametrize("role,label", [
    ("numbered_insight", "观点索引"), ("action_checklist", "行动清单"),
    ("logic_path", "逻辑路径"), ("section_summary", "阶段小结"),
])
def test_only_selected_route_uses_time_codes_and_clapper(monkeypatch, role, label):
    monkeypatch.setenv("WVD_RENDERER_PILOT", "1")
    article = parse_markdown("# 换书\n\n1. 01\n2. **挑书**\\\n   先看看。\n3. SHOT LIST")
    slot = {
        "component_type": role, "variant": compiler.visual_system_variant(role, THEME),
        "content_bindings": {"items": [f"block-002:item:{i}" for i in range(3)]},
    }
    selected = json.loads(json.dumps(compiler.visual_system_configuration(THEME)))
    old = compiler.base_visual_system_configuration(THEME)

    def draw(config):
        return render_component(slot, article, config["palette"], config, visual_system=THEME)

    rendered = draw(selected)
    doc = BeautifulSoup(rendered, "html.parser")
    assert label in doc.select_one("p[data-theme-static]").get_text()
    fields = doc.select("p[data-theme-field],p[data-editor-step-ref]")
    assert [item.get_text("|") for item in fields] == ["01", "挑书|先看看。", "SHOT LIST"]
    assert fields[1].strong.string == "挑书" and fields[1].br
    assert all("font-size:15px;" in item["style"] for item in fields)
    assert ("01:00" in doc.get_text()) == (role == "logic_path")
    assert rendered.count("cinema-clapper.png") == int(role == "logic_path")
    if role == "numbered_insight":
        proof = next(p for p in REVIEW_PROFILES if p["id"] == "proof")
        marker = fields[0].find_previous_sibling("span")
        assert marker.has_attr("data-theme-static") and marker.get_text() == "01"
        assert "font-size:20.14px;" in scale_preview_fonts(str(marker), proof)
    assert "01:00" in draw(old)
    monkeypatch.setenv("WVD_RENDERER_PILOT", "0")
    assert draw(selected) == draw(old)
    monkeypatch.setenv("WVD_RENDERER_PILOT", "1")
    slot["variant"] = compiler.visual_system_variant(role, "business_review")
    assert draw(selected) == draw(old)


def test_plain_lists_preserve_source_order_and_selected_sizes_without_slot_labels(monkeypatch):
    monkeypatch.setenv("WVD_RENDERER_PILOT", "1")
    article = parse_markdown("# 书摊\n\n- **纸板**\n- 纸笔\n\n试试看。\n\n1. 摆好。\n2. 摆好。")
    plan = compiler.apply_visual_system({**fixture_plan(article), "basic_roles": {}}, THEME)
    saved = json.loads(json.dumps(plan))
    monkeypatch.setattr(official_component_recipes, "OFFICIAL_COMPONENT_RECIPES", {})
    old = compiler.apply_visual_system(plan, THEME)
    assert "component_recipes" not in old["configuration"]
    assert "01:00" in render_preview(article, old, brand_profile={})
    doc = BeautifulSoup(render_preview(article, saved, brand_profile={}), "html.parser")
    bullets, numbers = doc.select('main > [data-list-role="neutral"]')
    assert not doc.main.select("p[data-theme-static]") and "01:00" not in doc.main.get_text()
    assert bullets.get_text(strip=True) == "纸板纸笔" and bullets.strong.string == "纸板"
    assert [s.get_text() for s in numbers.select("[data-theme-static]")] == ["01", "02"]
    fields = doc.select("p[data-editor-list-ref]")
    assert [p["data-editor-list-ref"] for p in fields] == [
        f"block-{block}:item:{n}" for block in ("002", "004") for n in (0, 1)
    ]
    assert all("font-size:15px;" in p["style"] for p in fields)
    assert "font-size:16px;" in doc.find("p", string="试试看。")["style"]


@pytest.mark.parametrize("role,bad", [
    ("ordered_list", {"field_sizes_px": {"item": 0}}),
    ("ordered_list", {"field_sizes_px": {"marker": 12}}),
    ("logic_path", {"default_variant": "plain_steps"}),
    ("logic_path", {"css": "color:red"}),
    ("table", {}),
])
def test_film_recipe_cannot_target_other_artwork_or_unbounded_css(role, bad):
    options = {"layout": "storyboard_track", "field_sizes_px": {"item": 15}}
    if role == "logic_path":
        options["default_variant"] = compiler.visual_system_variant(role, THEME)
    with pytest.raises(ValueError):
        validate_component_recipes({"version": 1, "roles": {role: {**options, **bad}}})
