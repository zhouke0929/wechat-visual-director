"""Maintenance rehearsal: one editing rule vs. one theme's saved artwork."""

from dataclasses import replace
import json
from unittest.mock import patch

import pytest

from test_theme_install_gate import content, manifest
from visual_director import reading_rules, theme_packs
from visual_director.brief_compiler import apply_visual_system
from visual_director.component_catalog import COMPONENT_CATALOG, VISUAL_SYSTEM_ORDER
from visual_director.parser import parse_markdown
from visual_director.publication import strip_workbench_editor_attributes
from visual_director.renderer import render_preview
from visual_director.semantic_content import BoundSemanticContent
from visual_director.theme_fixture_plan import fixture_plan


@pytest.fixture
def same_article(tmp_path, monkeypatch):
    # The real v1 package has its own drawing, and inherits from the very
    # theme whose private reading recipe will be changed in the second test.
    monkeypatch.setenv("WVD_RENDERER_PILOT", "1")
    monkeypatch.delenv("WVD_READING_RULES_PILOT", raising=False)
    registry = {k: getattr(theme_packs, k) for k in ("_pack_dir", "_reserved_ids", "_installed", "_load_errors")}
    with patch.multiple(theme_packs, **registry):
        theme_packs.configure_theme_packs(tmp_path / "packs", reserved_ids=VISUAL_SYSTEM_ORDER)
        pack = dict(manifest(), id="local_scope", base_theme="pop_poster")
        theme_packs.install_theme_pack_bytes(content(pack), "local_scope.json")
        article = parse_markdown("# 交稿前\n\n1. 看标题。\n2. 再核对时间。\n3. 再核对时间。")
        block = next(b for b in article.blocks if b.type == "ordered_list")
        refs = [f"{block.id}:item:{i}" for i in range(3)]
        definition = COMPONENT_CATALOG["logic_path"]
        plan = fixture_plan(article, [{
            "slot_id": "slot-001", "component_type": "logic_path", "semantic_role": "logic_path",
            "variant": definition["primary_variant"], "fallback_variant": definition["fallback_variant"],
            "anchor_block_id": block.id, "consume_block_ids": [block.id], "content_bindings": {"items": refs},
            "emphasis": "secondary", "selection_reason": "固定步骤样本", "facts_locked": True,
        }])
        themes = ("light_reading", "pop_poster", "pixel_live", pack["id"])
        selected = {theme: apply_visual_system(plan, theme) for theme in themes}
        yield article, json.loads(json.dumps(selected)), refs


def test_one_shared_editing_rule_reaches_all_projectors_without_redesign(same_article, monkeypatch):
    article, plans, refs = same_article
    previews = {theme: render_preview(article, plan, brand_profile={}) for theme, plan in plans.items()}
    # Simulate omitting the edit hook on the third item in the shared binding.
    # The repeated text in the second item must keep its own hook.
    original = BoundSemanticContent.step_fields

    def protect_one(self, *, editable=False):
        return [replace(field, editable=False) if field.reference == refs[2] else field
                for field in original(self, editable=editable)]

    monkeypatch.setattr(BoundSemanticContent, "step_fields", protect_one)
    for theme, plan in plans.items():
        before = previews[theme]
        assert before.count("再核对时间。") == 2
        assert all(before.count(f' data-editor-step-ref="{ref}"') == 1 for ref in refs), theme
        after = render_preview(article, plan, brand_profile={})
        assert after == before.replace(f' data-editor-step-ref="{refs[2]}"', ""), theme
        assert strip_workbench_editor_attributes(after) == strip_workbench_editor_attributes(before), theme


def test_one_private_weight_applies_only_to_new_selections_not_inheritors(same_article, monkeypatch):
    article, plans, _ = same_article
    registered = reading_rules.THEME_READING_OVERRIDES
    poster = registered["pop_poster"]
    original_weight = poster["step_body"]["weight"]
    probe = {**poster, "step_body": {**poster["step_body"], "weight": 537}}
    previews = {theme: render_preview(article, plan, brand_profile={}) for theme, plan in plans.items()}
    monkeypatch.setattr(reading_rules, "THEME_READING_OVERRIDES", {**registered, "pop_poster": probe})
    for theme, saved in plans.items():
        before = previews[theme]
        assert render_preview(article, saved, brand_profile={}) == before, theme
        selected = apply_visual_system(saved, theme)
        after = render_preview(article, selected, brand_profile={})
        if theme == "pop_poster":
            assert after.count("font-weight:537;") == 3
            assert after.replace("font-weight:537;", f"font-weight:{original_weight};") == before
        else:
            assert after == before, theme
