"""New packs inherit live official themes only; snapshots are tested separately."""
from __future__ import annotations

import json
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from test_backup_catalog import isolated_app  # noqa: F401 - import the API after isolating its registry
from test_theme_review import manifest
from visual_director import cli, theme_packs
from visual_director.brief_compiler import EditorialBriefCompileError, base_visual_system_configuration
from visual_director.component_catalog import VISUAL_SYSTEM_ORDER
from visual_director.theme_gallery import build_theme_gallery


RETIRED = ("city_wayfinding", "round_table_bistro", "soft_emboss", "ticket_and_stub")
HEADERS = {"X-Local-Intent": "local-operator"}


@pytest.fixture
def client(tmp_path, isolated_app, monkeypatch):
    for name in ("_pack_dir", "_reserved_ids", "_installed", "_load_errors"):
        monkeypatch.setattr(theme_packs, name, getattr(theme_packs, name))
    app = isolated_app(str(tmp_path / "inheritance.db"))
    with closing(app.state.repository.connection), TestClient(app) as session:
        yield session


@pytest.mark.parametrize("theme_id", RETIRED)
@pytest.mark.parametrize("field", ["id", "base_theme"])
def test_offline_review_and_workbench_reject_same_retired_reference(client, tmp_path, capsys, theme_id, field):
    source = tmp_path / "theme.json"
    source.write_text(json.dumps({**manifest(), field: theme_id}), encoding="utf-8")
    out = tmp_path / "review"
    code = cli.run(["theme", "review", "--file", str(source), "--output", str(out),
                    "--image", str(tmp_path / "unused.png"), "--json"])
    error = json.loads(capsys.readouterr().out)["error"]
    assert code != 0 and error["code"] == "theme_review_failed" and not out.exists()
    issue, = error["details"]["field_errors"]
    assert issue["field"] == field and theme_id in issue["message"]
    assert theme_id in error["message"]

    for endpoint in ("/api/v1/theme-packs/validate", "/api/v1/theme-packs"):
        response = client.post(endpoint, headers=HEADERS, files={"theme_file": (source.name, source.read_bytes())})
        assert response.status_code == 422
        error = response.json()["error"]
        assert error["code"] == "theme_pack_invalid"
        assert error["details"]["field_errors"] == [issue]
        assert theme_id in error["message"]
    assert theme_packs.installed_theme_packs() == []
    assert not list(client.app.state.theme_pack_dir.iterdir())


@pytest.mark.parametrize("theme_id", RETIRED)
def test_retired_directory_is_preserved_and_cannot_register_as_another_pack(client, theme_id):
    root = client.app.state.theme_pack_dir
    path = root / theme_id / "theme.json"
    path.parent.mkdir()
    old = json.dumps(manifest()).encode()
    path.write_bytes(old)
    theme_packs.configure_theme_packs(root, reserved_ids=VISUAL_SYSTEM_ORDER)
    assert theme_packs.installed_theme_packs() == []
    for spelling in (theme_id, theme_id.upper()):
        result = client.delete(f"/api/v1/theme-packs/{spelling}", headers=HEADERS)
        assert result.status_code == 409 and result.json()["error"]["code"] == "theme_pack_protected"
    assert path.read_bytes() == old


@pytest.mark.parametrize("parent", (*RETIRED, "not_a_theme"))
def test_reserved_name_does_not_make_a_parent_or_resolve_to_editorial_contrast(parent):
    with pytest.raises(theme_packs.ThemePackError) as exc:
        theme_packs.validate_theme_pack_manifest({**manifest(), "base_theme": parent},
                                                 reserved_ids=(*VISUAL_SYSTEM_ORDER, parent))
    assert [e["field"] for e in exc.value.field_errors] == ["base_theme"]
    with pytest.raises(EditorialBriefCompileError):
        base_visual_system_configuration(parent)


def test_unavailable_child_keeps_file_and_can_be_repaired(client):
    root = client.app.state.theme_pack_dir
    pack = manifest()
    path = root / pack["id"] / "theme.json"
    path.parent.mkdir()
    invalid = json.dumps({**pack, "base_theme": "city_wayfinding"}).encode()
    path.write_bytes(invalid)
    theme_packs.configure_theme_packs(root, reserved_ids=VISUAL_SYSTEM_ORDER)
    item, = build_theme_gallery(theme_id=f"unavailable:{pack['id']}")
    assert item["availability"] == "unavailable" and not item["article_preview_html"]
    assert "city_wayfinding" in item["diagnostic"]["message"]
    assert path.read_bytes() == invalid
    theme_packs.install_theme_pack_bytes(json.dumps(pack).encode(), "theme.json")
    assert theme_packs.theme_pack_load_errors() == []
    assert theme_packs.theme_pack(pack["id"])["base_theme"] == pack["base_theme"]


@pytest.mark.parametrize("parent", VISUAL_SYSTEM_ORDER)
def test_palette_only_child_keeps_the_selected_official_layout(client, parent):
    value = manifest()
    del value["design_system"]
    value["base_theme"] = parent
    theme_packs.install_theme_pack_bytes(json.dumps(value).encode(), "theme.json")
    child = base_visual_system_configuration(value["id"])
    expected = base_visual_system_configuration(parent)
    assert child["base_theme"] == parent and child["palette"] == value["palette"]
    for field in ("heading_variant", "list_variant", "quote_variant", "table_variant", "generated_design_system"):
        assert child.get(field) == expected.get(field)
