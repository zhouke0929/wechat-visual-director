"""A workbench must deliver what its own window previewed, not another window's edits."""

import hashlib
import json

import pytest
from fastapi.testclient import TestClient

from test_article_images import _check_document, _png, illustrated  # noqa: F401 - shared fixture
from visual_director import main
from visual_director.image_provider import MockImageProvider
from visual_director.main import create_app


@pytest.fixture
def windows(illustrated):
    a, artifact, expected, *_ = illustrated
    repo = a.app.state.repository
    record = repo.get_artifact_record(artifact)
    url = f'/api/v1/article-tasks/{record["task_id"]}'
    plan = f'{url}/plans/{record["plan_id"]}'
    # Separate SQLite connections: another writer must not be serialized by A's process lock.
    with TestClient(create_app(repo.database_path, image_provider=MockImageProvider())) as b:
        _switch(b, plan, "structured_grid")
        expected["image-slot-002"] = _replace(b, plan, "red")
        yield a, b, url, plan, expected


def _switch(client, plan, theme):
    revision = client.get(plan).json()["plan"]["revision"]
    result = client.patch(plan + "/theme", json={"visual_system": theme, "expected_plan_revision": revision})
    assert result.status_code == 200, result.text


def _replace(client, plan, color):
    slot = client.get(plan + "/image-slots").json()["items"][1]
    endpoint = f'{plan}/image-slots/{slot["image_slot_id"]}'
    result = client.post(endpoint + "/replace", files=_png(color),
                         data={"expected_image_revision": slot["state"]["image_revision"]})
    assert result.status_code == 200, result.text
    state = result.json()["image_slot"]
    return next(c["output_sha256"] for c in state["candidates"] if c["id"] == state["selected_candidate_id"])


def _edit(client, url):
    editor = client.get(url + "/content-editor").json()
    result = client.patch(url + "/content-editor", json={
        "expected_revision": editor["revision"], "target": "block", "block_id": "block-007",
        "content": "把工具放回架子。",
    })
    assert result.status_code == 200, result.text
    assert result.json()["delivery_guard"] == client.get(url).json()["delivery_guard"]


def _preview(client, url):
    detail = client.get(url).json()
    task = detail["task"]
    editor = client.get(url + "/content-editor").json()
    preview = client.get(editor["preview_url"])
    assert preview.status_code == 200, preview.text[:500]
    guard = editor["delivery_guard"]
    assert guard == detail["delivery_guard"]
    assert guard["task_id"] == task["id"] and guard["plan_id"] == task["selected_plan_id"]
    assert guard["content_revision"] == editor["revision"]
    return {
        "expected_task_version": task["version"], "expected_content_revision": editor["revision"],
        "expected_delivery_guard": guard, "metadata": task["publication_draft_metadata"],
    }


def _copy(client, url, request):
    guard = request["expected_delivery_guard"]
    return client.get(url + "/clipboard", headers={"X-Local-Intent": "local-operator"}, params={
        "plan_id": guard["plan_id"], "plan_revision": guard["plan_revision"],
        "content_revision": guard["content_revision"], "expected_body_hash": guard["body_hash"],
    })


def _freeze(client, url, request):
    return client.post(url + "/publication-revisions", headers={"Idempotency-Key": "freeze-guard"}, json=request)


def _conflict(result):
    assert result.status_code == 409, result.text[:400]
    assert result.json()["error"]["code"] == "version_conflict"
    assert "html" not in result.json()


@pytest.mark.parametrize("field", ["plan_id", "task_id", "plan_revision", "content_revision"])
def test_edit_cannot_mix_a_current_hash_with_another_proof(windows, field):
    a, _, url, _, _ = windows
    expected = _preview(a, url)
    guard = expected["expected_delivery_guard"]
    altered = {**guard, field: "other" if isinstance(guard[field], str) else guard[field] + 1}
    response = a.patch(url + "/content-editor", json={
        "expected_revision": guard["content_revision"], "target": "block", "block_id": "block-007",
        "content": "不能把另一版稿子的内容保存到这里。", "expected_delivery_guard": altered,
    })
    _conflict(response)
    assert _preview(a, url) == expected


@pytest.mark.parametrize("change", ["theme", "text", "selected", "source", "metadata"])
def test_stale_preview_cannot_deliver_a_newer_version(windows, change):
    a, b, url, plan, _ = windows
    request = _preview(a, url)
    if change == "theme":
        _switch(b, plan, "toy_storybook")
    elif change == "text":
        _edit(b, url)
    elif change == "selected":
        _replace(b, plan, "green")
    elif change == "source":
        changed = b.post(url + "/preflight/findings/source_image_requires_import/replace-asset",
                         data={"expected_task_version": request["expected_task_version"], "block_id": "block-003"},
                         files=_png("green"))
        assert changed.status_code == 200, changed.text
        # Refreshing only the task counter does not acknowledge the new picture.
        request["expected_task_version"] = changed.json()["task"]["version"]
    else:
        assert b.patch(url + "/publication-draft", json={"author": "新署名"}).status_code == 200
    copied = _copy(a, url, request)
    frozen = _freeze(a, url, request)
    if change == "metadata":
        assert copied.status_code == 200
    else:
        _conflict(copied)
    _conflict(frozen)
    assert not a.get(url + "/publication-revisions").json()["items"]


def test_working_copy_rechecks_adopted_images_after_packaging(windows, monkeypatch):
    a, b, url, plan, _ = windows
    request = _preview(a, url)
    build = main.build_clipboard_payload

    def concurrent_write(*args, **kwargs):
        payload = build(*args, **kwargs)
        _replace(b, plan, "green")
        return payload

    with monkeypatch.context() as m:
        m.setattr(main, "build_clipboard_payload", concurrent_write)
        _conflict(_copy(a, url, request))
    assert _copy(a, url, _preview(a, url)).status_code == 200


def test_autosave_does_not_silently_acknowledge_an_unseen_theme(windows):
    a, b, url, plan, _ = windows
    previous = _preview(a, url)["expected_delivery_guard"]
    _switch(b, plan, "toy_storybook")
    edit = {"target": "block", "block_id": "block-007", "content": "再检查一次。",
            "expected_revision": previous["content_revision"], "expected_delivery_guard": previous}
    _conflict(a.patch(url + "/content-editor", json=edit))
    latest = _preview(a, url)["expected_delivery_guard"]
    assert latest["content_revision"] == previous["content_revision"]
    saved = a.patch(url + "/content-editor", json={**edit, "expected_delivery_guard": latest})
    assert saved.status_code == 200, saved.text
    assert saved.json()["delivery_guard"]["plan_revision"] == latest["plan_revision"]
    assert edit["content"] in a.get(saved.json()["preview_url"]).text


@pytest.mark.parametrize("change", ["selected", "text", "theme", "metadata", "legacy_selected", "legacy_text"])
def test_concurrent_write_after_render_is_rejected_before_commit(windows, monkeypatch, change):
    a, b, url, plan, _ = windows
    request = _preview(a, url)
    if change.startswith("legacy_"):
        request = {"expected_task_version": request["expected_task_version"]}
    repo = a.app.state.repository
    commit = repo.create_publication_revision

    def concurrent_write(**kwargs):
        assert kwargs["revision"]["frozen_html"] and kwargs["assets"]
        if change in {"selected", "legacy_selected"}:
            _replace(b, plan, "green")
        elif change == "theme":
            _switch(b, plan, "toy_storybook")
        elif change == "metadata":
            assert b.patch(url + "/publication-draft", json={"digest": "另一段摘要"}).status_code == 200
        else:
            _edit(b, url)
        return commit(**kwargs)

    with monkeypatch.context() as m:
        m.setattr(repo, "create_publication_revision", concurrent_write)
        _conflict(_freeze(a, url, request))
    assert not a.get(url + "/publication-revisions").json()["items"]
    assert not list(repo.publication_asset_dir.iterdir())
    fresh = _preview(a, url)
    frozen = _freeze(a, url, fresh)
    assert frozen.status_code == 201, frozen.text
    assert _freeze(a, url, fresh).json()["revision"]["id"] == frozen.json()["revision"]["id"]
    assert len(a.get(url + "/publication-revisions").json()["items"]) == 1


def test_cover_recrop_invalidates_freeze_only_even_if_task_counter_was_refetched(windows):
    a, b, url, plan, _ = windows
    covers = plan + "/cover-candidates"
    selected = b.post(covers + "/fallback", json={"expected_task_version": b.get(url).json()["task"]["version"]})
    assert selected.status_code == 200, selected.text
    before = _preview(a, url)
    candidate = selected.json()["candidate"]["id"]
    changed = b.post(f"{covers}/{candidate}/crop", json={
        "expected_task_version": before["expected_task_version"], "scale": 1.7, "offset_x": 0.4, "offset_y": 0.1,
    })
    assert changed.status_code == 200, changed.text
    after = _preview(b, url)
    assert before["expected_delivery_guard"]["cover_hash"] != after["expected_delivery_guard"]["cover_hash"]
    assert before["expected_delivery_guard"]["body_hash"] == after["expected_delivery_guard"]["body_hash"]
    before["expected_task_version"] = after["expected_task_version"]
    assert _copy(a, url, before).status_code == 200
    _conflict(_freeze(a, url, before))
    frozen = _freeze(a, url, after)
    assert frozen.status_code == 201, frozen.text
    revision = frozen.json()["revision"]
    assets = a.app.state.repository.list_publication_assets(revision["id"])
    cover, = [item for item in assets if item["asset_role"] == "cover"]
    assert cover["output_sha256"] == changed.json()["workspace"]["selected_cover"]["output_sha256"]


def test_frozen_legacy_task_without_report_is_readable_and_unchanged(windows):
    a, _, url, _, _ = windows
    request = _preview(a, url)
    frozen = _freeze(a, url, request)
    assert frozen.status_code == 201, frozen.text
    task_id = frozen.json()["task"]["id"]
    repo = a.app.state.repository
    summary = repo.get_task(task_id)["input_summary"]
    summary.pop("preflight_report")
    with repo.connection:
        repo.connection.execute("UPDATE tasks SET input_summary_json = ? WHERE id = ?", (json.dumps(summary), task_id))
    result = a.get(url)
    assert result.status_code == 200, result.text
    assert result.json()["next_action"] == "ready_to_confirm"
    assert "preflight_report" not in repo.get_task(task_id)["input_summary"]
    assert _freeze(a, url, request).json()["revision"]["id"] == frozen.json()["revision"]["id"]


def test_new_candidates_do_not_change_preview_copy_freeze_or_mock_draft(windows):
    a, b, url, plan, expected = windows
    _switch(a, plan, "toy_storybook")
    metadata = {"author": "林一", "digest": "现场修理实录", "content_source_url": "https://example.org/note",
                "show_cover_pic": False}
    assert a.patch(url + "/publication-draft", json=metadata).status_code == 200
    request = _preview(a, url)
    _check_document(a, a.get(a.get(url + "/content-editor").json()["preview_url"]).text, expected)

    slot = b.get(plan + "/image-slots").json()["items"][1]
    candidate = b.post(f'{plan}/image-slots/{slot["image_slot_id"]}/generate', json={
        "mode": "regenerate", "expected_image_revision": slot["state"]["image_revision"],
    })
    assert candidate.status_code == 200, candidate.text
    assert candidate.json()["image_slot"]["selected_candidate_id"] == slot["state"]["selected_candidate_id"]
    generated = b.post(plan + "/cover-candidates/generate", json={
        "expected_task_version": request["expected_task_version"],
    })
    assert generated.status_code == 200, generated.text
    assert _preview(b, url) == request

    copied = _copy(a, url, request)
    assert copied.status_code == 200, copied.text[:400]
    working = copied.json()
    assert working["cover_url"] is None and "林一" not in working["text"] and "现场修理实录" not in working["text"]
    _check_document(a, working["html"], expected)
    frozen = _freeze(a, url, request)
    assert frozen.status_code == 201, frozen.text
    revision = frozen.json()["revision"]
    assert revision["metadata"] == {"title": working["title"], **metadata}
    assert revision["plan_revision"] == request["expected_delivery_guard"]["plan_revision"]
    endpoint = f'/api/v1/publication-revisions/{revision["id"]}'
    frozen_copy = a.get(endpoint + "/clipboard").json()
    assert frozen_copy["text"] == working["text"]
    _check_document(a, a.get(revision["preview_url"]).text, expected)
    _check_document(a, frozen_copy["html"], expected)
    cover = generated.json()["workspace"]["selected_cover"]
    assert hashlib.sha256(a.get(frozen_copy["cover_url"]).content).hexdigest() == cover["output_sha256"]
    draft = a.post(endpoint + "/draft-operations", headers={"Idempotency-Key": "mock-guard"}, json={
        "expected_task_version": frozen.json()["task"]["version"], "draft_slot": "primary", "simulation_mode": "success",
    })
    assert draft.status_code == 200, draft.text
    operation = draft.json()["operation"]
    assert operation["provider"] == "mock" and operation["status"] == "succeeded"
    receipt = operation["confirmation"]
    assert receipt["revision_id"] == revision["id"]
    for key in ("normalized_hash", "preflight_report_hash", "frozen_html_hash", "asset_manifest_hash"):
        assert receipt[key] == revision[key]
    assert _freeze(a, url, request).json()["revision"]["id"] == revision["id"]
