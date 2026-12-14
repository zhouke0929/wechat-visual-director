"""Historical article snapshots survive retirement of the theme or its parent."""

import pytest

from test_backup_catalog import isolated_app  # noqa: F401 - shared isolated startup
from test_theme_v1_journey import open_workbench  # noqa: F401
from visual_director import theme_packs
from visual_director.brief_compiler import base_visual_system_configuration
from visual_director.parser import parse_markdown
from visual_director.renderer import render_preview


def _save_old_article(client, retired, inherited):
    from test_logic_path_pilot import MARKDOWN, _prepare_task
    from test_theme_install_gate import content, manifest

    # Like the retired-table fixture, stand in for the vanished layout with
    # a real generated design. Seed a saved revision, not a new theme choice.
    task, selected, block_id = _prepare_task(client, "retro_window")
    repository = client.app.state.repository
    plan = repository.get_plan(selected["task_id"], selected["id"])
    config = base_visual_system_configuration("retro_window")
    theme = retired
    if inherited:
        pack = manifest()
        theme = "archive_child"
        pack.update(id=theme, base_theme=retired)
        del pack["design_system"]
        path = client.app.state.theme_pack_dir / theme / "theme.json"
        path.parent.mkdir()
        path.write_bytes(content(pack))
        config.update(base_theme=retired, palette=pack["palette"], accent=pack["palette"]["primary"],
                      theme_pack_version=pack["version"])
    config.update(theme_id=theme, visual_system=theme, theme_kit=f"user_pack:{theme}")
    plan.update(configuration=config, visual_system=theme, style_mode=theme, revision=plan["revision"] + 1)
    plan["image_art_direction"]["visual_system"] = theme
    # Older recommendations did not necessarily store a list of alternatives.
    plan["visual_system_metadata"] = {
        "visual_system": theme, "label": theme, "recommended_visual_system": retired,
    }
    saved = repository.save_plan_revision(
        task_id=plan["task_id"], plan_id=plan["id"], plan=plan,
        html_document=render_preview(parse_markdown(MARKDOWN), plan, brand_profile=client.app.state.brand_profile),
        change_reason="historical_snapshot", event_type="visual_theme_switched", event_payload={},
    )
    return task, saved, block_id


@pytest.mark.parametrize("retired,inherited", [("ticket_and_stub", False), ("city_wayfinding", True)])
def test_old_article_can_be_edited_and_delivered_without_its_theme(open_workbench, retired, inherited):
    from test_delivery_guard import _copy, _freeze, _preview
    from test_logic_path_pilot import EDITED, ITEMS, REPEATED

    with open_workbench() as client:
        task, plan, block_id = _save_old_article(client, retired, inherited)
        before = _copy(client, task, _preview(client, task)).raise_for_status().json()["html"]
        assert plan["configuration"]["accent"] in before and before.count(REPEATED) == 2

    with open_workbench() as client:
        assert theme_packs.theme_pack(plan["visual_system"]) is None
        if inherited:
            error, = theme_packs.theme_pack_load_errors()
            assert error["label"] == plan["visual_system"]
            assert [e["field"] for e in error["field_errors"]] == ["base_theme"]
        assert _copy(client, task, _preview(client, task)).raise_for_status().json()["html"] == before
        editor = client.get(task + "/content-editor").raise_for_status().json()
        client.patch(task + "/content-editor", json={
            "expected_revision": editor["revision"], "expected_delivery_guard": editor["delivery_guard"],
            "target": "block", "block_id": block_id, "content": [*ITEMS[:2], EDITED, *ITEMS[3:]],
        }).raise_for_status()
        saved = client.get(task + "/plans/" + plan["id"]).raise_for_status().json()["plan"]
        assert saved["visual_system"] == plan["visual_system"]
        assert saved["configuration"] == plan["configuration"]
        preview = _preview(client, task)
        copied = _copy(client, task, preview).raise_for_status().json()["html"]
        assert copied.count(EDITED) == 1 and copied.replace(EDITED, REPEATED) == before
        frozen = _freeze(client, task, preview).raise_for_status().json()["revision"]
        url = "/api/v1/publication-revisions/" + frozen["id"] + "/clipboard"
        assert client.get(url).raise_for_status().json()["html"] == copied


def test_refresh_and_undo_replay_a_snapshot_but_switch_cannot_reselect_it(open_workbench):
    from test_theme_only_undo import current, switch, undo

    retired = "soft_emboss"
    with open_workbench() as client:
        task, old, _ = _save_old_article(client, retired, False)
        url = task + "/plans/" + old["id"]
        switch(client, url, retired, refresh_current=True)
        assert current(client, url)["configuration"] == old["configuration"]

        for theme in ("structured_grid", "light_reading"):
            selected = switch(client, url, theme)
            assert selected["visual_system"] == theme
            metadata = selected["visual_system_metadata"]
            assert not metadata["recommended_by_history"]
            assert retired not in {option["value"] for option in metadata["available_visual_systems"]}
        switched = current(client, url)
        rejected = client.patch(url + "/theme", json={
            "expected_plan_revision": switched["revision"], "visual_system": retired,
        })
        assert rejected.status_code == 422 and rejected.json()["error"]["code"] == "theme_unavailable"
        assert current(client, url) == switched
        assert undo(client, url).raise_for_status().json()["plan"]["visual_system"] == "structured_grid"
        undo(client, url).raise_for_status()
        restored = current(client, url)
        assert restored["visual_system"] == retired
        assert restored["configuration"] == old["configuration"]
        assert restored["preview_content_hash"] == old["preview_content_hash"]
