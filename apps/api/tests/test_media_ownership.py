"""A reused cover must come from a currently adopted, intact body image."""

import pytest

from test_article_images import _png, illustrated  # noqa: F401 - windows fixture
from test_delivery_guard import _replace, windows  # noqa: F401
from visual_director import main
from visual_director.delivery_guard import DeliverySnapshot
from visual_director.image_selection import body_images
from visual_director.publication import materialize_document_images


def reuse_request(client, task, plan, source_type):
    workspace = client.get(plan + "/cover-candidates").json()
    source = next(item for item in workspace["reuse_sources"] if item["source_type"] == source_type)
    return dict(source_type=source_type, source_id=source["source_id"],
                expected_task_version=client.get(task).json()["task"]["version"])


@pytest.mark.parametrize("source", ["accepted_body_image", "controlled_source_image"])
def test_reuse_rechecks_the_specific_image_under_the_insert_lock(windows, monkeypatch, source):
    worker, author, task, plan, _ = windows
    payload = reuse_request(worker, task, plan, source)
    endpoint = plan + "/cover-candidates"
    repo = worker.app.state.repository
    write = repo.add_cover_candidate

    def swap_before_insert(**kwargs):
        if source == "accepted_body_image":
            first = author.get(plan + "/image-slots").json()["items"][0]
            result = author.post(plan + "/image-slots/" + first["image_slot_id"] + "/skip",
                                 json={"expected_image_revision": first["state"]["image_revision"]})
        else:
            result = author.post(task + "/preflight/findings/source_image_requires_import/replace-asset",
                                 data={"expected_task_version": payload["expected_task_version"], "block_id": "block-003"},
                                 files=_png("blue"))
        assert result.status_code == 200, result.text
        return write(**kwargs)

    before = worker.get(endpoint).json()
    with monkeypatch.context() as patch:
        patch.setattr(repo, "add_cover_candidate", swap_before_insert)
        conflict = worker.post(endpoint + "/reuse", json=payload)
    assert conflict.status_code == 409, conflict.text[:150]
    after = worker.get(endpoint).json()
    assert after["candidates"] == before["candidates"]
    assert after["selected_cover"] == before["selected_cover"]
    assert not list(repo.image_asset_dir.glob("cover-*"))
    fresh = reuse_request(worker, task, plan, source)
    assert fresh["source_id"] != payload["source_id"]
    assert worker.post(endpoint + "/reuse", json=fresh).status_code == 200


@pytest.mark.parametrize("source", ["accepted_body_image", "controlled_source_image"])
@pytest.mark.parametrize("during_fit", [False, True])
def test_reuse_does_not_import_substituted_file_bytes(windows, source, during_fit, monkeypatch):
    worker, _, task, plan, _ = windows
    repo = worker.app.state.repository
    payload = reuse_request(worker, task, plan, source)
    loader = repo.get_preflight_asset if source == "controlled_source_image" else repo.get_image_candidate_asset
    path, _ = loader(payload["source_id"])
    changed = _png("purple")["image_file"][1]
    if during_fit:
        fit = main._fit_cover

        def swap_file(content):
            path.write_bytes(changed)
            return fit(content)

        monkeypatch.setattr(main, "_fit_cover", swap_file)
    else:
        path.write_bytes(changed)
    endpoint = plan + "/cover-candidates"
    result = worker.post(endpoint + "/reuse", json=payload)
    assert result.status_code == 409, result.text[:150]
    assert not worker.get(endpoint).json()["candidates"]


def test_unrelated_slot_change_does_not_cancel_reuse(windows, monkeypatch):
    worker, author, task, plan, _ = windows
    payload = reuse_request(worker, task, plan, "accepted_body_image")
    fit = main._fit_cover

    def swap_another_slot(content):
        _replace(author, plan, "yellow")
        return fit(content)

    monkeypatch.setattr(main, "_fit_cover", swap_another_slot)
    result = worker.post(plan + "/cover-candidates/reuse", json=payload)
    assert result.status_code == 200, result.text
    assert result.json()["candidate"]["source_resource_id"] == payload["source_id"]


@pytest.mark.parametrize("wrong_key", ["task_id", "plan_id", "image_slot_id"])
def test_legacy_and_current_decisions_agree_across_preview_guard_and_reuse(wrong_key):
    owner = {"task_id": "article", "plan_id": "plan", "image_slot_id": "position"}
    image = dict(owner, id="chosen", output_sha256="digest", content_url="/test-image", width=640, height=480)
    selected = dict(owner, status="failed", decision="accepted", selected_candidate_id="chosen",
                    candidates=[image])
    task = dict(id="article", content_edits={}, normalized_hash="source", title="标题")
    plan = dict(id="plan", revision=3, preview_artifact_id="preview")
    anchor = '<section id="position" class="image-slot-anchor"></section>'

    def check(state):
        guard = DeliverySnapshot(task, plan, [], [state]).guard
        markup = materialize_document_images(anchor, [state], [])
        assets = [item.asset for item in body_images([], [state])]
        return guard, markup, assets

    guard, markup, assets = check(selected)
    assert image["content_url"] in markup and assets == [image]
    legacy = {**selected, "status": "accepted"}
    del legacy["decision"]
    assert check(legacy) == (guard, markup, assets)
    bad = {**image, wrong_key: "elsewhere"}
    bad_guard, bad_markup, missing = check({**selected, "candidates": [bad]})
    assert bad_guard != guard and bad_markup == anchor and missing == [None]
    _, skipped, absent = check({**selected, "status": "accepted", "decision": "skipped"})
    assert skipped == "" and absent == []
