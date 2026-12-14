"""Exercise shipped files, not manifests generated from the runtime catalog."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from visual_director import component_catalog as catalog, theme_gallery, theme_layouts, theme_packs, theme_review
from visual_director.theme_delivery import theme_layout_coverage

ROOT = Path(__file__).resolve().parents[3]
TEMPLATE = ROOT / "skills/wechat-visual-director/assets/theme-pack-template.json"
BUNDLED = ROOT / "apps/api/src/visual_director/bundled_themes"
FILES = [*(BUNDLED / (name + ".json") for name in theme_packs.BUNDLED_THEME_IDS), TEMPLATE]
EXTRA = "future_test_component"


@pytest.fixture(params=["current", "extended", "reordered"])
def runtime(request, monkeypatch):
    components = catalog.CORE_THEME_COMPONENTS
    fields = dict(theme_layouts.ROLE_FIELDS)
    if request.param == "extended":
        components = (*components, EXTRA)
        fields[EXTRA] = ({"title"}, None)
    elif request.param == "reordered":
        components = tuple(reversed(components))
        fields = dict(reversed(fields.items()))
    monkeypatch.setattr(catalog, "CORE_THEME_COMPONENTS", components)
    monkeypatch.setattr(theme_gallery, "CORE_THEME_COMPONENTS", components)
    monkeypatch.setattr(theme_layouts, "ROLE_FIELDS", fields)
    # Simulate a new process for offline tools that imported catalogs by value.
    if hasattr(theme_review, "ROLE_FIELDS"):
        monkeypatch.setattr(theme_review, "ROLE_FIELDS", fields)
    if hasattr(theme_review, "CORE_THEME_COMPONENTS"):
        monkeypatch.setattr(theme_review, "CORE_THEME_COMPONENTS", components)
    theme_packs._bundled_theme_pack.cache_clear()
    yield components
    theme_packs._bundled_theme_pack.cache_clear()


@pytest.mark.parametrize("file", FILES, ids=lambda path: path.stem)
def test_v1_files_keep_their_contract(runtime, file):
    reserved = catalog.VISUAL_SYSTEM_ORDER if file == TEMPLATE else catalog.LEGACY_VISUAL_SYSTEM_ORDER
    data = file.read_bytes()
    original = json.loads(data)
    manifest = theme_packs.validate_theme_pack_bytes(data, file.name, reserved_ids=reserved, core_components=runtime)
    assert manifest["component_contract"] == original["component_contract"]
    assert len(manifest["component_contract"]["coverage"]) == 12
    coverage = theme_layout_coverage(manifest)
    assert coverage["covered_count"] == coverage["total_count"] == 21
    assert coverage["status"] == "complete"
    if file != TEMPLATE:
        assert theme_packs.theme_pack(file.stem) == manifest


def test_contract_matches_published_schema():
    from visual_director.theme_pack_v1 import THEME_PACK_SCHEMA_VERSION, V1_LAYOUT_FIELDS, V1_THEME_COMPONENTS

    schema = json.loads((ROOT / "contracts/theme-pack-v1.schema.json").read_bytes())["properties"]
    assert schema["schema_version"]["const"] == THEME_PACK_SCHEMA_VERSION
    coverage = schema["component_contract"]["properties"]["coverage"]
    assert coverage["minItems"] == coverage["maxItems"] == len(V1_THEME_COMPONENTS)
    assert tuple(item["const"] for item in coverage["prefixItems"]) == V1_THEME_COMPONENTS
    layouts = schema["design_system"]["properties"]["layouts"]
    assert set(layouts["propertyNames"]["enum"]) == set(V1_LAYOUT_FIELDS)


@pytest.mark.parametrize("change", ["missing", "duplicate", "reversed", "extra"])
def test_caller_cannot_redefine_v1_coverage(change):
    data = json.loads(TEMPLATE.read_bytes())
    roles = data["component_contract"]["coverage"]
    if change == "missing":
        roles.pop()
    elif change == "duplicate":
        roles[-1] = roles[0]
    elif change == "reversed":
        roles.reverse()
    else:
        roles.append(EXTRA)
    with pytest.raises(theme_packs.ThemePackError) as exc:
        theme_packs.validate_theme_pack_manifest(data, reserved_ids=catalog.VISUAL_SYSTEM_ORDER, core_components=roles)
    assert [e["field"] for e in exc.value.field_errors] == ["component_contract.coverage"]


def test_new_layout_or_changed_field_does_not_rewrite_v1(monkeypatch):
    fields = {**theme_layouts.ROLE_FIELDS, EXTRA: ({"body"}, None), "lead": ({"title"}, None)}
    monkeypatch.setattr(theme_layouts, "ROLE_FIELDS", fields)
    data = json.loads(TEMPLATE.read_bytes())
    data["design_system"]["layouts"] = {"lead": {"type": "field", "bind": "body"}}
    manifest = theme_packs.validate_theme_pack_manifest(data, reserved_ids=catalog.VISUAL_SYSTEM_ORDER)
    coverage = theme_layout_coverage(manifest)
    assert coverage["status"] == "partial"
    assert coverage["covered_roles"] == ["lead"]
    assert len(coverage["missing_roles"]) == 20 and EXTRA not in coverage["missing_roles"]
    for role, bind in [(EXTRA, "body"), ("lead", "title")]:
        data["design_system"]["layouts"] = {role: {"type": "field", "bind": bind}}
        with pytest.raises(theme_packs.ThemePackError) as exc:
            theme_packs.validate_theme_pack_manifest(data, reserved_ids=catalog.VISUAL_SYSTEM_ORDER)
        assert any(e["field"].startswith("design_system.layouts") for e in exc.value.field_errors)


@pytest.mark.parametrize("theme", ["light_reading", "toy_storybook"])
def test_gallery_shows_ready_samples_in_runtime_order(runtime, theme):
    summary, = theme_gallery.build_theme_gallery(theme_id=theme, summary=True)
    detail, = theme_gallery.build_theme_gallery(theme_id=theme)
    expected = [role for role in runtime if role != EXTRA]
    assert [sample["component_type"] for sample in detail["components"]] == expected
    assert summary["semantic_component_count"] == detail["semantic_component_count"] == len(expected)


def test_offline_review_keeps_v1_role_order(runtime, tmp_path):
    from visual_director.theme_pack_v1 import V1_LAYOUT_FIELDS

    photo = ROOT / "site/assets/generated/coffee-repeat-scene.webp"
    report = theme_review.build_theme_review(TEMPLATE, tmp_path / "review", photo)
    assert report["ok"] and report["missing_roles"] == []
    assert report["production_check"]["checked_roles"] == list(V1_LAYOUT_FIELDS)
    for page in report["pages"]:
        assert page["roles"] == [
            role for role in V1_LAYOUT_FIELDS if page["length"] == "short" or role != "divider"
        ]
