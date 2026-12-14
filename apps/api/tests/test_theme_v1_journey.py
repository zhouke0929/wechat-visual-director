"""A runtime change must not orphan an installed v1 pack or its saved articles."""

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from test_backup_catalog import isolated_app  # noqa: F401 - load main only after isolating the app
from visual_director.image_provider import ManualImageProvider


@pytest.fixture
def open_workbench(tmp_path, isolated_app):
    from visual_director.component_catalog import CORE_THEME_COMPONENTS, VISUAL_SYSTEM_ORDER
    from visual_director.theme_packs import configure_theme_packs

    database = str(tmp_path / "data" / "theme-v1.db")

    def start():
        return TestClient(isolated_app(database, image_provider=ManualImageProvider()))

    yield start
    # App startup replaces the process-wide registry. Do not leak our pack to the next test.
    configure_theme_packs(tmp_path / "empty", reserved_ids=VISUAL_SYSTEM_ORDER, core_components=CORE_THEME_COMPONENTS)


def _simulate_upgrade(monkeypatch, mode):
    from visual_director import component_catalog, main, theme_layouts, theme_production

    components = component_catalog.CORE_THEME_COMPONENTS
    fields = theme_layouts.ROLE_FIELDS
    if mode == "extend":
        components = (*components, "future_note")
        fields = {**fields, "future_note": ({"body"}, None)}
    else:
        components = tuple(reversed(components))
        fields = dict(reversed(fields.items()))
    # Older startup and delivery modules imported these catalogs by value.
    for module in (component_catalog, main, theme_production):
        if hasattr(module, "CORE_THEME_COMPONENTS"):
            monkeypatch.setattr(module, "CORE_THEME_COMPONENTS", components)
    for module in (theme_layouts, theme_production):
        if hasattr(module, "ROLE_FIELDS"):
            monkeypatch.setattr(module, "ROLE_FIELDS", fields)


def _check_step_targets(client, task, block_id, expected):
    editor = client.get(task + "/content-editor").raise_for_status().json()
    markup = client.get(editor["preview_url"]).raise_for_status().text
    steps = BeautifulSoup(markup, "html.parser").select("[data-editor-step-ref]")
    assert [s["data-editor-step-ref"] for s in steps] == [f"{block_id}:item:{i}" for i in range(4)]
    assert [s.get_text(strip=True) for s in steps[1:3]] == expected
    return editor


@pytest.mark.parametrize("mode", ["baseline", "extend", "reorder"])
def test_installed_v1_pack_and_saved_revision_survive_runtime_change(monkeypatch, open_workbench, mode):
    from test_delivery_guard import _copy, _freeze, _preview, _switch
    from test_logic_path_pilot import EDITED, ITEMS, REPEATED, _assert_delivery, _prepare_task
    from test_theme_install_gate import HEADERS, content, manifest
    from visual_director import theme_packs

    monkeypatch.setenv("WVD_RENDERER_PILOT", "1")
    pack = manifest()
    pack["id"] = "archive_v1"
    pack["palette"]["primary"] = "#274763"
    files = {"theme_file": ("theme.json", content(pack), "application/json")}
    with open_workbench() as client:
        result = client.post("/api/v1/theme-packs", headers=HEADERS, files=files).raise_for_status().json()
        installed = result["manifest"]
        coverage = result["delivery_report"]["coverage"]
        assert coverage["status"] == "complete"
        task, plan, block_id = _prepare_task(client, pack["id"])
        _check_step_targets(client, task, block_id, [REPEATED, REPEATED])
        frozen = _freeze(client, task, _preview(client, task)).raise_for_status().json()
        url = "/api/v1/publication-revisions/" + frozen["revision"]["id"]
        before = client.get(url + "/content").raise_for_status().content
        copied = client.get(url + "/clipboard").raise_for_status().json()["html"]
        assert copied.count(REPEATED) == 2
        assert pack["palette"]["primary"] in copied

    if mode != "baseline":
        _simulate_upgrade(monkeypatch, mode)
    with open_workbench() as client:
        assert client.get(url + "/content").raise_for_status().content == before
        assert client.get(url + "/clipboard").raise_for_status().json()["html"] == copied
        assert not theme_packs.theme_pack_load_errors()
        assert client.get("/api/v1/theme-packs").raise_for_status().json()["items"] == [installed]
        validated = client.post("/api/v1/theme-packs/validate", headers=HEADERS, files=files).raise_for_status().json()
        assert validated["manifest"] == installed
        assert validated["delivery_report"]["coverage"] == coverage
        client.post(url + "/continue-editing", json={
            "expected_task_version": frozen["task"]["version"],
        }).raise_for_status()
        editor = _check_step_targets(client, task, block_id, [REPEATED, REPEATED])
        changed = list(ITEMS)
        changed[2] = EDITED
        client.patch(task + "/content-editor", json={
            "expected_revision": editor["revision"], "expected_delivery_guard": editor["delivery_guard"],
            "target": "block", "block_id": block_id, "content": changed,
        }).raise_for_status()
        plan_url = task + "/plans/" + plan["id"]
        for theme in ("structured_grid", pack["id"]):
            _switch(client, plan_url, theme)
            assert client.get(plan_url).raise_for_status().json()["plan"]["visual_system"] == theme
            _check_step_targets(client, task, block_id, [REPEATED, EDITED])
            payload = _copy(client, task, _preview(client, task)).raise_for_status().json()
            _assert_delivery(payload["html"])
            assert (pack["palette"]["primary"] in payload["html"]) == (theme == pack["id"])
        assert client.get(url + "/content").raise_for_status().content == before
