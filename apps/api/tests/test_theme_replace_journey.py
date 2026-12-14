"""Replacing an installed theme changes future selections, never saved articles."""

import os
from pathlib import Path
from typing import NamedTuple

import pytest

from test_backup_catalog import isolated_app  # noqa: F401 - isolate main before import
from test_theme_v1_journey import open_workbench  # noqa: F401


PACKS = "/api/v1/theme-packs"
THEME = "replace_journey"


class Article(NamedTuple):
    task: str
    plan: dict
    copied: str
    revision: str
    frozen: bytes


@pytest.fixture
def versions(open_workbench):
    from test_theme_install_gate import manifest

    first, second = manifest(), manifest()
    first["id"] = THEME
    second.update(id=THEME, version="2.0.0", base_theme="structured_grid")
    second["palette"]["primary"] = "#274763"
    second["design_system"]["layouts"]["heading"]["marker_width"] = 18
    return first, second


def _install(client, pack, **fields):
    from test_theme_install_gate import HEADERS, content

    files = {"theme_file": (f"theme-{pack['version']}.json", content(pack), "application/json")}
    return client.post(PACKS, headers=HEADERS, files=files, data=fields)


def _replacement(client, pack):
    conflict = _install(client, pack)
    assert conflict.status_code == 409, conflict.text
    return {"action": "replace", "expected_conflict": conflict.json()["error"]["details"]["conflict"]["token"]}


def _save_article(client, pack):
    from test_delivery_guard import _copy, _preview
    from test_logic_path_pilot import REPEATED, _prepare_task
    from test_theme_only_undo import current

    task, selected, _ = _prepare_task(client, THEME)
    plan = current(client, task + "/plans/" + selected["id"])
    config = plan["configuration"]
    assert config["theme_pack_version"] == pack["version"]
    assert config["base_theme"] == pack["base_theme"]
    assert config["accent"] == pack["palette"]["primary"]
    preview = _preview(client, task)
    copied = _copy(client, task, preview).raise_for_status().json()["html"]
    assert config["accent"] in copied and copied.count(REPEATED) == 2
    result = client.post(task + "/publication-revisions", json=preview,
                         headers={"Idempotency-Key": plan["id"]}).raise_for_status().json()
    revision = "/api/v1/publication-revisions/" + result["revision"]["id"]
    frozen = client.get(revision + "/content").raise_for_status().content
    client.post(revision + "/continue-editing", json={
        "expected_task_version": result["task"]["version"],
    }).raise_for_status()
    return Article(task, plan, copied, revision, frozen)


def _assert_kept(client, article, *, refresh=False):
    from test_delivery_guard import _copy, _preview
    from test_theme_only_undo import current, switch

    url = article.task + "/plans/" + article.plan["id"]
    # Re-render with the opposite version installed: a cached preview alone isn't proof.
    if refresh:
        switch(client, url, THEME, refresh_current=True)
    plan = current(client, url)
    assert plan["configuration"] == article.plan["configuration"]
    assert plan["preview_content_hash"] == article.plan["preview_content_hash"]
    copied = _copy(client, article.task, _preview(client, article.task)).raise_for_status().json()
    assert copied["html"] == article.copied
    assert client.get(article.revision + "/content").raise_for_status().content == article.frozen
    assert client.get(article.revision + "/clipboard").raise_for_status().json()["html"] == article.copied


def test_replace_restart_and_undo_only_affect_future_selections(open_workbench, versions):
    from test_theme_install_gate import HEADERS

    first, second = versions
    with open_workbench() as client:
        _install(client, first).raise_for_status()
        original = _save_article(client, first)
        confirmed = _replacement(client, second)
        replaced = _install(client, second, **confirmed).raise_for_status().json()
        _assert_kept(client, original)

    with open_workbench() as client:
        _assert_kept(client, original, refresh=True)
        updated = _save_article(client, second)
        assert updated.copied != original.copied
        client.post(f"{PACKS}/{THEME}/undo-replace", headers=HEADERS,
                    json={"expected_undo": replaced["undo_token"]}).raise_for_status()
        _assert_kept(client, original)
        _assert_kept(client, updated)

    with open_workbench() as client:
        restored = _save_article(client, first)
        assert restored.plan["configuration"] == original.plan["configuration"]
        assert restored.copied == original.copied
        _assert_kept(client, updated, refresh=True)
        _assert_kept(client, original)


def test_local_fallback_cover_uses_saved_palette_and_base_after_replace(open_workbench, versions):
    from test_logic_path_pilot import _prepare_task

    def fallback(client, task, plan):
        version = client.get(task).raise_for_status().json()["task"]["version"]
        result = client.post(task + "/plans/" + plan["id"] + "/cover-candidates/fallback",
                             json={"expected_task_version": version}).raise_for_status().json()
        return result["candidate"]["output_sha256"], result["workspace"]["selected_cover"]["output_sha256"]

    first, second = versions
    with open_workbench() as client:
        _install(client, first).raise_for_status()
        task, plan, _ = _prepare_task(client, THEME)
        before = fallback(client, task, plan)
        _install(client, second, **_replacement(client, second)).raise_for_status()

    with open_workbench() as client:
        covers = client.get(task + "/plans/" + plan["id"] + "/cover-candidates").raise_for_status().json()
        assert covers["selected_cover"]["output_sha256"] == before[1]
        assert fallback(client, task, plan) == before
        new_task, new_plan, _ = _prepare_task(client, THEME)
        assert fallback(client, new_task, new_plan) != before


def test_interrupted_replace_keeps_old_pack_and_article_after_restart(open_workbench, versions, monkeypatch):
    first, second = versions
    with open_workbench() as client:
        installed = _install(client, first).raise_for_status().json()["manifest"]
        original = _save_article(client, first)
        destination = client.app.state.theme_pack_dir / THEME
        saved = (destination / "theme.json").read_bytes()
        confirmed = _replacement(client, second)
        replace = os.replace
        interrupted = False

        def fail_once(source, target):
            nonlocal interrupted
            if Path(target) == destination and not interrupted:
                interrupted = True
                raise OSError("simulated failure swapping in the new theme")
            return replace(source, target)

        with monkeypatch.context() as patch:
            patch.setattr(os, "replace", fail_once)
            failed = _install(client, second, **confirmed)
        assert interrupted and failed.status_code == 500, failed.text
        assert failed.json()["error"]["code"] == "theme_pack_install_failed"
        assert (destination / "theme.json").read_bytes() == saved
        assert client.get(PACKS).raise_for_status().json()["items"] == [installed]
        _assert_kept(client, original)

    with open_workbench() as client:
        assert client.get(PACKS).raise_for_status().json()["items"] == [installed]
        _assert_kept(client, original, refresh=True)
        assert _save_article(client, first).copied == original.copied
