"""The theme picker navigates theme changes, not cover or editorial revisions."""
import pytest
from fastapi.testclient import TestClient

from host_fixture import submit_fixture
from test_cover_concept_prompt import CONCEPT, ORIGINAL, OTHER, _import, _prepare, _revise
from visual_director.image_provider import ManualImageProvider
from visual_director.main import create_app


@pytest.fixture
def workbench(tmp_path):
    app = create_app(str(tmp_path / "undo.db"), image_provider=ManualImageProvider())
    with TestClient(app) as client:
        task, plan, _ = _prepare(client)
        yield client, task, plan


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def current(client, plan):
    return ok(client.get(plan))["plan"]


def switch(client, plan, theme, **fields):
    return ok(client.patch(plan + "/theme", json={"expected_plan_revision": current(client, plan)["revision"],
                                                "visual_system": theme, **fields}))["plan"]


def undo(client, plan, revision=None):
    if revision is None:
        revision = current(client, plan)["revision"]
    return client.post(plan + "/theme/undo", json={"expected_plan_revision": revision})


def assert_nothing_to_undo(client, task, plan):
    before = current(client, plan)
    assert before["can_undo_theme"] is False
    listed, = ok(client.get(task + "/plans"))["plans"]
    assert listed["can_undo_theme"] is False
    refusal = undo(client, plan)
    assert refusal.status_code == 409 and refusal.json()["error"]["code"] == "nothing_to_undo_theme"
    assert current(client, plan) == before


def other_themes(original):
    return [t for t in ("cinematic_story", "toy_storybook", "structured_grid", "weekend_fieldnotes") if t != original]


def test_cover_or_render_only_history_never_enables_theme_undo(workbench):
    c, task, plan = workbench
    first = current(c, plan)
    _revise(c, plan, first["revision"], OTHER)
    assert_nothing_to_undo(c, task, plan)
    switch(c, plan, first["visual_system"], refresh_current=True)
    assert_nothing_to_undo(c, task, plan)


def test_theme_undo_keeps_saved_text_source_validation_and_selected_crop(workbench):
    c, task, plan = workbench
    original = current(c, plan)
    target = other_themes(original["visual_system"])[0]
    applied = switch(c, plan, target)
    assert applied["can_undo_theme"] is True
    stamp = _revise(c, plan, applied["revision"], OTHER)
    covers = plan + "/cover-candidates"
    context = plan + "/host-image-context?asset_type=cover"
    request, = ok(c.get(context))["requests"]
    candidate = ok(_import(c, plan, request))["candidate"]
    chosen = ok(c.post(covers + f'/{candidate["id"]}/crop', json={
        "scale": 1.5, "offset_x": 0.06, "offset_y": -0.1,
        "expected_task_version": ok(c.get(task))["task"]["version"],
    }))["workspace"]
    assert chosen["cover_source_status"] == "current" and chosen["candidates"][0]["selected"]

    def edit_quote(text):
        editor = ok(c.get(task + "/content-editor"))
        return ok(c.patch(task + "/content-editor", json={"target": "block", "block_id": "block-002",
                                                        "expected_revision": editor["revision"], "content": text}))

    replacement = "蓝斑没有渗到纸上，这次观察的结果不同了。"
    edit_quote(replacement)
    assert ok(c.get(covers))["cover_source_status"] == "source_changed"
    assert undo(c, plan, applied["revision"]).status_code == 409  # Do not apply against a stale screen.
    assert current(c, plan)["visual_system"] == target
    result = ok(undo(c, plan))
    restored = result["plan"]
    assert restored["visual_system"] == original["visual_system"]
    assert restored["cover_concept"] == OTHER and restored["cover_concept_revision"] == stamp
    assert replacement in c.get(result["preview_url"]).text
    ws = ok(c.get(covers))
    card, = ws["candidates"]
    assert card["id"] == candidate["id"] and card["output_sha256"] == candidate["output_sha256"]
    assert card["selected"] and ws["selected_cover"] == chosen["selected_cover"]
    assert card["machine_checks"]["crop_transform"] == chosen["candidates"][0]["machine_checks"]["crop_transform"]
    assert ws["cover_source_status"] == card["cover_concept_status"] == "source_changed"
    assert card["cover_theme_mismatch"] is True  # different artwork is not a different source
    assert ok(c.get(context))["requests"] == []
    edit_quote(ORIGINAL)
    ws = ok(c.get(covers))
    assert ws["cover_source_status"] == ws["candidates"][0]["cover_concept_status"] == "current"
    assert ws["selected_cover"] == chosen["selected_cover"]
    assert_nothing_to_undo(c, task, plan)


def test_consecutive_theme_undo_and_new_branch_do_not_visit_abandoned_theme(workbench):
    c, task, plan = workbench
    first = current(c, plan)["visual_system"]
    second, third, branch = other_themes(first)[:3]
    switch(c, plan, second)
    last = switch(c, plan, third)
    _revise(c, plan, last["revision"], OTHER)
    assert ok(undo(c, plan))["plan"]["visual_system"] == second
    switch(c, plan, branch)
    for theme in (second, first):
        restored = ok(undo(c, plan))["plan"]
        assert restored["visual_system"] == theme and restored["cover_concept"] == OTHER
    assert_nothing_to_undo(c, task, plan)


def test_autosave_in_another_window_during_undo_cannot_replace_newer_preview(workbench, monkeypatch, tmp_path):
    c, task, plan = workbench
    original = current(c, plan)["visual_system"]
    applied = switch(c, plan, other_themes(original)[0])
    # The UI supplied the CURRENT plan revision. A content save after rendering does
    # not increment that revision, so checking the plan revision alone is insufficient.
    repo = c.app.state.repository
    write = repo.save_plan_revision
    text = "这句是在另一个窗口刚刚保存的。"
    with TestClient(create_app(str(tmp_path / "undo.db"), image_provider=ManualImageProvider())) as other:
        def interrupted(**kw):
            editor = ok(other.get(task + "/content-editor"))
            ok(other.patch(task + "/content-editor", json={"target": "block", "block_id": "block-002",
                    "expected_revision": editor["revision"], "content": text}))
            return write(**kw)

        with monkeypatch.context() as patch:
            patch.setattr(repo, "save_plan_revision", interrupted)
            assert undo(c, plan, applied["revision"]).status_code == 409
    after = ok(c.get(plan))
    assert after["plan"]["revision"] == applied["revision"] and after["plan"]["visual_system"] == applied["visual_system"]
    assert text in c.get(after["preview_url"]).text
    retry = ok(undo(c, plan))
    assert retry["plan"]["visual_system"] == original and text in c.get(retry["preview_url"]).text


def test_explicit_plan_restore_still_restores_the_concept_with_a_new_identity(workbench):
    c, _, plan = workbench
    initial = current(c, plan)
    changed = switch(c, plan, other_themes(initial["visual_system"])[0])
    stamp = _revise(c, plan, changed["revision"], OTHER)
    ok(c.post(plan + f'/revisions/{initial["revision"]}/restore', json={"expected_plan_revision": stamp}))
    restored = current(c, plan)
    assert restored["visual_system"] == initial["visual_system"] and restored["cover_concept"] == CONCEPT
    assert restored["cover_concept_revision"] > stamp


def test_legacy_mixed_history_follows_live_branch_not_last_different_snapshot(workbench):
    c, task, plan = workbench
    start = current(c, plan)
    second, abandoned = other_themes(start["visual_system"])[:2]
    switch(c, plan, second)
    third = switch(c, plan, abandoned)
    # This endpoint existed before theme-specific undo and restores a WHOLE revision.
    reverted = ok(c.post(plan + "/undo", json={"expected_plan_revision": third["revision"]}))["plan"]
    assert reverted["visual_system"] == second
    stamp = _revise(c, plan, reverted["revision"], OTHER)

    # Represent a pre-upgrade database: no scope-specific stack in any JSON snapshot,
    # but all real switch, undo and cover events remain, as does the old mixed stack.
    conn = c.app.state.repository.connection
    with conn:
        for table in ("plans", "plan_revisions"):
            conn.execute(f"UPDATE {table} SET plan_json=json_remove(plan_json, '$.theme_undo_stack') WHERE task_id=?",
                         (task.rsplit("/", 1)[1],))
    assert current(c, plan)["can_undo_theme"]
    restored = ok(undo(c, plan))["plan"]
    assert restored["visual_system"] == start["visual_system"]
    assert restored["cover_concept"] == OTHER and restored["cover_concept_revision"] == stamp
    assert_nothing_to_undo(c, task, plan)


def test_keep_manual_component_choice_even_when_author_returns_to_theme_default(tmp_path):
    app = create_app(str(tmp_path / "variants.db"), image_provider=ManualImageProvider())
    with TestClient(app) as c:
        md = "# 出发前\n\n按顺序处理三件事。\n\n1. 拿上车票\n2. 确认站台\n3. 检票上车"
        task = c.post("/api/v1/article-tasks", files={"markdown_file": ("trip.md", md.encode(), "text/markdown")}).json()["task"]
        url = "/api/v1/article-tasks/" + task["id"]
        assert submit_fixture(c, url, task["version"]).status_code == 202
        initial, = ok(c.get(url + "/plans"))["plans"]
        plan = url + "/plans/" + initial["id"]
        target = other_themes(initial["visual_system"])[0]
        slot, = initial["slots"]

        def set_variant(variant):
            ok(c.patch(plan + "/slots/" + slot["slot_id"], json={"variant": variant,
                       "expected_plan_revision": current(c, plan)["revision"]}))

        themed_slot, = switch(c, plan, target)["slots"]
        theme_default = themed_slot["variant"]
        custom = next(v["value"] for v in themed_slot["variant_options"] if v["value"] != theme_default)
        ok(undo(c, plan))
        if current(c, plan)["slots"][0]["variant"] != custom:
            set_variant(custom)
        switch(c, plan, target)
        assert ok(undo(c, plan))["plan"]["slots"][0]["variant"] == custom

        switch(c, plan, target)
        set_variant(custom)
        set_variant(theme_default)  # deliberate manual choice, not a theme side effect
        restored = ok(undo(c, plan))["plan"]
        assert restored["visual_system"] == initial["visual_system"]
        result_slot, = restored["slots"]
        assert result_slot["slot_id"] == slot["slot_id"] and result_slot["variant"] == theme_default
        assert restored["image_slots"] == initial["image_slots"]
