"""A slow image operation must still belong to its source when the writer commits."""
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from host_fixture import submit_fixture
from visual_director.image_provider import ImageProviderError, MockImageProvider
from visual_director.main import create_app


def _png(color="green", size=(480, 270)):
    image = BytesIO()
    Image.new("RGB", size, color).save(image, "PNG")
    return {"image_file": ("photo.png", image.getvalue(), "image/png")}


def _article(client, source):
    md = f"# 观察记录\n\n{source}\n\n收起笔记。"
    task = client.post("/api/v1/article-tasks", files={
        "markdown_file": ("note.md", md.encode(), "text/markdown"),
    }).json()["task"]
    url = f'/api/v1/article-tasks/{task["id"]}'
    submitted = submit_fixture(client, url, task["version"])
    assert submitted.status_code == 202, submitted.text
    plan, = client.get(url + "/plans").json()["plans"]
    plan_url = f'{url}/plans/{plan["id"]}'
    slot, = plan["image_slots"]
    assert slot["source_block_ids"] == ["block-002"]
    return url, plan_url, f'{plan_url}/image-slots/{slot["image_slot_id"]}'


@pytest.fixture
def windows(tmp_path):
    db = str(tmp_path / "images.db")
    with (TestClient(create_app(db, image_provider=MockImageProvider())) as worker,
          TestClient(create_app(db, image_provider=MockImageProvider())) as author):
        try:
            yield worker, author, *_article(author, "木椅少了一条腿。")
        finally:
            worker.app.state.repository.connection.close()
            author.app.state.repository.connection.close()


def _edit(client, url, block="block-002"):
    result = client.patch(url + "/content-editor", json={
        "expected_revision": 0, "target": "block", "block_id": block, "content": "窗外下起了雨。",
    })
    assert result.status_code == 200, result.text


def _request(client, plan):
    issued, = client.get(plan + "/host-image-context").json()["requests"]
    return issued


def _send(client, slot, issued):
    return client.post(slot + "/host-import", data={
        k: issued[k] for k in ("request_id", "expected_plan_revision", "expected_image_revision")
    }, files=_png())


def _state(client, plan):
    return client.get(plan + "/image-slots").json()["items"][0]["state"]


def test_return_with_matching_slot_and_revision_but_another_article_is_rejected(windows):
    worker, author, _, plan, _ = windows
    _, rain_plan, rain_slot = _article(author, "雨水落在窗台。")
    issued = _request(worker, plan)
    rain = _request(worker, rain_plan)
    assert issued["image_slot_id"] == rain["image_slot_id"]
    assert issued["expected_image_revision"] == rain["expected_image_revision"]
    assert _send(worker, rain_slot, issued).status_code == 409
    assert not _state(author, rain_plan)["candidates"]
    assert _send(worker, rain_slot, rain).status_code == 200


@pytest.mark.parametrize("action", ["host", "api", "upload", "accept"])
def test_source_edit_between_validation_and_commit_leaves_no_side_effects(windows, monkeypatch, action):
    worker, author, url, plan, slot = windows
    repo = worker.app.state.repository
    if action == "accept":
        assert _send(worker, slot, _request(worker, plan)).status_code == 200
    prior = _state(worker, plan)
    files = set(repo.image_asset_dir.iterdir())
    method = "decide_image_slot" if action == "accept" else "add_image_candidate"
    write = getattr(repo, method)

    def edit_before_write(**kwargs):
        _edit(author, url)
        return write(**kwargs)

    monkeypatch.setattr(repo, method, edit_before_write)
    revision = {"expected_image_revision": prior["image_revision"]}
    if action == "host":
        result = _send(worker, slot, _request(worker, plan))
    elif action == "api":
        result = worker.post(slot + "/generate", json={**revision, "mode": "start"})
    elif action == "upload":
        result = worker.post(slot + "/replace", data=revision, files=_png())
    else:
        candidate, = prior["candidates"]
        result = worker.post(f'{slot}/candidates/{candidate["id"]}/accept', json=revision)
    assert result.status_code == 409, result.text[:250]
    state = _state(author, plan)
    assert state["image_revision"] == prior["image_revision"]
    assert state["selected_candidate_id"] is None
    assert [c["id"] for c in state["candidates"]] == [c["id"] for c in prior["candidates"]]
    assert set(repo.image_asset_dir.iterdir()) == files


def test_failed_generation_for_an_old_source_does_not_mark_the_current_slot_failed(windows, monkeypatch):
    worker, author, url, plan, slot = windows
    before = _state(author, plan)

    def fail_after_edit(**kwargs):
        _edit(author, url)
        raise ImageProviderError("failed", "生成失败", retryable=True)

    monkeypatch.setattr(worker.app.state.image_provider, "generate", fail_after_edit)
    result = worker.post(slot + "/generate", json={"mode": "start", "expected_image_revision": before["image_revision"]})
    assert result.status_code == 409, result.text
    assert _state(author, plan) == before


def test_stale_api_generation_is_rejected_before_the_provider_runs(windows, monkeypatch):
    worker, author, _, plan, slot = windows
    old = _state(worker, plan)
    replaced = author.post(slot + "/replace", data={"expected_image_revision": old["image_revision"]}, files=_png())
    assert replaced.status_code == 200, replaced.text
    calls = []
    generate = worker.app.state.image_provider.generate

    def record(**kwargs):
        calls.append(kwargs)
        return generate(**kwargs)

    monkeypatch.setattr(worker.app.state.image_provider, "generate", record)
    result = worker.post(slot + "/generate", json={"mode": "start", "expected_image_revision": old["image_revision"]})
    assert result.status_code == 409 and not calls
    assert _state(author, plan)["selected_candidate_id"] == replaced.json()["image_slot"]["selected_candidate_id"]


def test_late_theme_switch_and_unrelated_edit_keep_generated_direction_and_manual_selection(windows, monkeypatch):
    worker, author, url, plan, slot = windows
    replaced = author.post(slot + "/replace", data={"expected_image_revision": 1}, files=_png("red"))
    assert replaced.status_code == 200, replaced.text
    original = replaced.json()["image_slot"]["selected_candidate_id"]
    issued = _request(worker, plan)
    original_theme = worker.get(plan).json()["plan"]["visual_system"]
    new_theme = "toy_storybook" if original_theme != "toy_storybook" else "structured_grid"
    repo = worker.app.state.repository
    write = repo.add_image_candidate

    def change_before_write(**kwargs):
        _edit(author, url, "block-003")
        changed = author.patch(plan + "/theme", json={
            "visual_system": new_theme, "expected_plan_revision": issued["expected_plan_revision"],
        })
        assert changed.status_code == 200, changed.text
        return write(**kwargs)

    monkeypatch.setattr(repo, "add_image_candidate", change_before_write)
    result = _send(worker, slot, issued)
    assert result.status_code == 200, result.text
    state = _state(author, plan)
    assert state["decision"] == "replaced" and state["selected_candidate_id"] == original
    previous, candidate = state["candidates"]
    assert candidate["human_decision"] == "pending"
    checks = candidate["machine_checks"]
    assert checks["source_fingerprint"] == issued["source_fingerprint"] == previous["machine_checks"]["source_fingerprint"]
    assert checks["host_generation"]["generated_plan_revision"] == issued["expected_plan_revision"]
    assert checks["host_generation"]["imported_plan_revision"] == issued["expected_plan_revision"] + 1
    assert result.json()["theme_compatibility"] == candidate["theme_compatibility"]


def test_freeze_during_import_retains_the_adopted_image_and_rejects_the_late_result(windows, monkeypatch):
    worker, author, url, plan, slot = windows
    version = author.get(url).json()["task"]["version"]
    cover = author.post(url + "/preflight/findings/missing_cover/replace-asset",
                        data={"expected_task_version": version}, files=_png("grey", (1080, 864)))
    assert cover.status_code == 200, cover.text
    replaced = author.post(slot + "/replace", data={"expected_image_revision": 1}, files=_png("red"))
    assert replaced.status_code == 200, replaced.text
    before = _state(author, plan)
    repo = worker.app.state.repository
    files = set(repo.image_asset_dir.iterdir())
    write = repo.add_image_candidate

    def freeze_before_write(**kwargs):
        frozen = author.post(url + "/publication-revisions", headers={"Idempotency-Key": "freeze-images"},
                             json={"expected_task_version": cover.json()["task"]["version"]})
        assert frozen.status_code == 201, frozen.text
        return write(**kwargs)

    monkeypatch.setattr(repo, "add_image_candidate", freeze_before_write)
    result = _send(worker, slot, _request(worker, plan))
    assert result.status_code == 409, result.text
    assert result.json()["error"]["code"] == "publication_revision_locked"
    assert _state(author, plan) == before
    assert set(repo.image_asset_dir.iterdir()) == files
    assert author.get(url).json()["task"]["active_publication_revision_id"]
