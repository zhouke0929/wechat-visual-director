"""A new theme selection may recolor only the approved text, never an old article."""
import json
from copy import deepcopy

import pytest
from bs4 import BeautifulSoup

from visual_director import brief_compiler as compiler
from visual_director.component_presentation import validate_component_recipes
from visual_director.components import render_component
from visual_director.parser import parse_markdown
from visual_director.renderer import render_preview
from visual_director.theme_fixture_plan import fixture_plan


def _previous_config(config, role):
    # A pre-change snapshot can still contain unrelated recipes (e.g. logic_path).
    old = deepcopy(config)
    roles = old.get("component_recipes", {}).get("roles", {})
    roles.pop(role, None)
    if not roles:
        old.pop("component_recipes", None)
    return old


def test_future_timeline_recolors_only_before_label_not_content_or_manual_variant(monkeypatch):
    monkeypatch.setenv("WVD_RENDERER_PILOT", "1")
    theme, role = "future_tech", "before_after_timeline"
    article = parse_markdown("# 动线\n\n变化前在门口取餐。\n\n变化后在窗边取餐。")
    selected = json.loads(json.dumps(compiler.visual_system_configuration(theme)))
    old = _previous_config(selected, role)

    def draw(config, variant):
        slot = {"component_type": role, "variant": variant,
                "content_bindings": {"before": "block-002", "after": "block-003"}}
        return render_component(slot, article, config["palette"], config, visual_system=theme)

    variant = compiler.visual_system_variant(role, theme)
    current = draw(selected, variant)
    label = BeautifulSoup(current, "html.parser").find("span", string="变化前")
    assert label and "color:#BC453A;" in label["style"]
    assert current.count("#BC453A") == 1
    assert current.replace("#BC453A", "#FF826E") == draw(old, variant)
    assert draw(selected, "paired_current") == draw(old, "paired_current")


def test_warm_ink_only_on_existing_paragraph_emphasis_when_reselecting_theme(monkeypatch):
    monkeypatch.setenv("WVD_RENDERER_PILOT", "1")
    article = parse_markdown(
        "# 咖啡店\n\n本文记录**动线**的变化。\n\n把**桌子**转向**窗边**。\n\n桌子没撤。\n\n"
        "> 请从**窗边**取餐。\n\n- 先看**菜单**。\n- 再点单。\n\n来源：**周六**观察。"
    )
    seed = fixture_plan(article)
    seed["basic_roles"] = {article.blocks[1].id: "lead"}
    old = compiler.apply_visual_system(seed, "warm_humanist")
    old["configuration"] = _previous_config(old["configuration"], "paragraph")
    saved = json.loads(json.dumps(compiler.apply_visual_system(old, "warm_humanist")))
    current = render_preview(article, saved, brand_profile={})
    doc = BeautifulSoup(current, "html.parser")
    hits = doc.select('main > p[data-editor-block-type="paragraph"] strong[style*="color:#B64C34;"]')
    assert [tag.get_text() for tag in hits] == ["桌子", "窗边"]
    assert current.count("#B64C34") == 2
    assert current.replace("#B64C34", "#D66B4D") == render_preview(article, old, brand_profile={})


@pytest.mark.parametrize("role,options", [
    ("paragraph", {"emphasis_ink": "#abcdef;background:red"}),
    ("paragraph", {"emphasis_ink": "accent"}),
    ("paragraph", {"before_label_ink": "#abcdef"}),
    ("before_after_timeline", {"before_label_ink": None}),
    ("before_after_timeline", {"before_label_ink": "#ABC"}),
    ("before_after_timeline", {"emphasis_ink": "#abcdef"}),
    ("before_after_timeline", {"before_label_ink": "#abcdef", "layout": "split_page_flip",
                               "default_variant": "vector_shift"}),
])
def test_ink_only_accepts_solid_colors_for_the_supported_text(role, options):
    with pytest.raises(ValueError):
        validate_component_recipes({"version": 1, "roles": {role: options}})
