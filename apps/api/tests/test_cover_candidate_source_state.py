"""Review signals describe the saved image; they never withdraw it or require a new one."""
import json
from io import BytesIO
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from test_api_workflow import _png_bytes
from test_cover_concept_workflow import CASES, setup_article
from visual_director.image_provider import MockImageProvider
from visual_director.main import create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(str(tmp_path / "review.db"), image_provider=MockImageProvider())) as c:
        yield c


def version(c, url):
    return c.get(url).json()["task"]["version"]


def edit_block(c, url, block, content):
    revision = c.get(url + "/content-editor").json()["revision"]
    change = c.patch(url + "/content-editor", json={
        "target": "block", "block_id": block, "expected_revision": revision, "content": content,
    })
    assert change.status_code == 200, change.text


def import_host_cover(c, plan_url, request=None):
    if request is None:
        request, = c.get(plan_url + "/host-image-context?asset_type=cover").json()["requests"]
    return c.post(plan_url + "/cover-candidates/host-import", data={
        k: request[k] for k in ("request_id", "expected_plan_revision", "expected_cover_candidate_count")
    }, files={"image_file": ("cover.png", _png_bytes(), "image/png")})


@pytest.mark.parametrize("origin", ["workbench", "host"])
def test_changed_quote_marks_the_image_but_preserves_selection_and_file(client, origin):
    c = client
    url, plan_url, _ = setup_article(c, CASES[0], with_concept=True)
    covers = plan_url + "/cover-candidates"
    response = (import_host_cover(c, plan_url) if origin == "host" else
                c.post(covers + "/generate", json={"expected_task_version": version(c, url)}))
    assert response.status_code == 200, response.text
    ws = response.json()["workspace"]
    candidate, = ws["candidates"]
    assert candidate["cover_concept_status"] == ws["cover_source_status"] == "current"
    assert "cover_theme_mismatch" not in candidate
    image_before = c.get(candidate["content_url"]).content
    select = covers + "/" + candidate["id"] + "/select"
    selected = None
    if origin == "workbench":
        first = c.post(select, json={"expected_task_version": version(c, url)})
        assert first.status_code == 200, first.text
        selected = first.json()["workspace"]["selected_cover"]

    edit_block(c, url, "block-002", "刚下过雨，两份样本被放回桌面。")
    assert c.get(covers).json()["candidates"][0]["cover_concept_status"] == "current"
    edit_block(c, url, "block-003", "取下叶子后，这次纸上没有留下叶脉。")
    ws = c.get(covers).json()
    reviewed, = ws["candidates"]
    assert ws["cover_source_status"] == reviewed["cover_concept_status"] == "source_changed"
    assert reviewed["selected"] is (selected is not None)
    assert reviewed["id"] == candidate["id"] and ws["selected_cover"] == selected
    assert c.get(reviewed["content_url"]).content == image_before
    context = c.get(plan_url + "/host-image-context?asset_type=cover").json()
    assert context["requests"] == [] and context["blocked_targets"][0]["reason"] == "cover_source_changed"
    again = c.post(select, json={"expected_task_version": version(c, url)})
    assert again.status_code == 200, again.text
    adopted = again.json()["workspace"]
    assert adopted["candidates"][0]["selected"] and adopted["candidates"][0]["cover_concept_status"] == "source_changed"
    edit_block(c, url, "block-003", CASES[0][0])
    restored = c.get(covers).json()
    assert restored["cover_source_status"] == restored["candidates"][0]["cover_concept_status"] == "current"
    assert restored["selected_cover"]["output_sha256"] == adopted["selected_cover"]["output_sha256"]


def test_host_can_repair_from_saved_article_blocks_without_replanning_or_losing_selected_cover(client):
    c = client
    url, plan_url, original = setup_article(c, CASES[0], with_concept=True)
    covers = plan_url + "/cover-candidates"
    image_context = plan_url + "/host-image-context?asset_type=cover"
    first = import_host_cover(c, plan_url)
    assert first.status_code == 200, first.text
    chosen = c.post(f"{covers}/{first.json()['candidate']['id']}/select",
                    json={"expected_task_version": version(c, url)})
    assert chosen.status_code == 200, chosen.text
    saved_cover = chosen.json()["workspace"]["selected_cover"]
    old_request, = c.get(image_context).json()["requests"]

    edit_block(c, url, "block-002", "第二天的雨停了，我们又把两份样本搬到桌上。")
    assert c.get(image_context).json()["requests"] == [old_request]

    updated_quote, new_scene = CASES[1]
    edit_block(c, url, "block-003", updated_quote)
    blocked = c.get(image_context).json()
    assert blocked["requests"] == [] and blocked["blocked_targets"][0]["reason"] == "cover_source_changed"
    old_result = import_host_cover(c, plan_url, old_request)
    assert old_result.status_code == 409
    assert old_result.json()["error"]["code"] == "host_cover_semantic_context_changed"

    # This is 'task context': even on an already selected plan it reads the saved edits,
    # unlike re-opening the original Markdown file. Do not submit another EditorialBrief.
    read = c.get(url + "/editorial-brief/context")
    assert read.status_code == 200, read.text
    blocks = read.json()["context"]["planner_input"]["article"]["blocks"]
    evidence, = (block for block in blocks if block["block_id"] == "block-003")
    assert evidence["type"] == "paragraph" and evidence["content"] == updated_quote
    repair_url = plan_url + "/cover-concept"
    revision = blocked["plan_revision"]
    invalid = c.patch(repair_url, json={"expected_plan_revision": revision, "cover_concept": original})
    assert invalid.status_code == 422 and invalid.json()["error"]["code"] == "cover_concept_invalid"
    before = c.get(plan_url).json()["plan"]
    repair = c.patch(repair_url, json={
        "expected_plan_revision": revision,
        "cover_concept": {"scene": new_scene, "source_refs": [
            {"block_id": evidence["block_id"], "quote": evidence["content"]},
        ]},
    })
    assert repair.status_code == 200, repair.text
    assert repair.json()["changed"] and repair.json()["plan_revision"] == revision + 1
    after = c.get(plan_url).json()["plan"]
    assert before["preview_artifact_id"] == after["preview_artifact_id"]
    assert before["image_slots"] == after["image_slots"] == []

    old_result = import_host_cover(c, plan_url, old_request)
    assert old_result.status_code == 409
    assert old_result.json()["error"]["code"] == "host_cover_semantic_context_changed"
    restored = c.get(image_context).json()
    assert restored["blocked_targets"] == []
    fresh, = restored["requests"]
    assert fresh["expected_plan_revision"] == repair.json()["plan_revision"]
    assert fresh["request_id"] != old_request["request_id"] and new_scene in fresh["prompt"]
    workspace = c.get(covers).json()
    assert workspace["cover_source_status"] == "current" and workspace["selected_cover"] == saved_cover
    previous, = workspace["candidates"]
    assert previous["cover_concept_status"] == "previous"
    assert previous["selected"] and previous["id"] == first.json()["candidate"]["id"]


def test_previous_concept_and_reused_images_are_not_marked_as_bound_to_the_edited_quote(client):
    c = client
    url, plan_url, concept = setup_article(c, CASES[0], with_concept=False)
    covers = plan_url + "/cover-candidates"
    assert "cover_source_status" not in c.get(covers).json()
    legacy = import_host_cover(c, plan_url)
    assert legacy.status_code == 200, legacy.text
    assert "cover_concept_status" not in legacy.json()["workspace"]["candidates"][0]
    p = c.get(plan_url).json()["plan"]
    revise = c.patch(plan_url + "/cover-concept", json={
        "expected_plan_revision": p["revision"], "cover_concept": concept,
    })
    assert revise.status_code == 200, revise.text
    switch = c.patch(plan_url + "/theme", json={
        "visual_system": "youth_campus", "expected_plan_revision": revise.json()["plan_revision"],
    })
    assert switch.status_code == 200, switch.text

    edit_block(c, url, "block-003", "取下叶子后，这次纸上没有留下叶脉。")
    ws = c.get(covers).json()
    assert ws["cover_source_status"] == "source_changed"
    source, = ws["reuse_sources"]
    reused = c.post(covers + "/reuse", json={
        "expected_task_version": version(c, url), "source_type": source["source_type"],
        "source_id": source["source_id"],
    })
    assert reused.status_code == 200, reused.text
    previous, unbound = reused.json()["workspace"]["candidates"]
    assert previous["cover_concept_status"] == "previous" and previous["cover_theme_mismatch"] is True
    assert "cover_concept_status" not in unbound and "cover_theme_mismatch" not in unbound


def test_freeze_after_source_edit_keeps_the_adopted_cover_without_reselection(client):
    c = client
    url, plan_url, _ = setup_article(c, CASES[0], with_concept=True)
    imported = import_host_cover(c, plan_url)
    assert imported.status_code == 200, imported.text
    candidate_id = imported.json()["candidate"]["id"]
    adopted = c.post(f"{plan_url}/cover-candidates/{candidate_id}/select",
                     json={"expected_task_version": version(c, url)})
    assert adopted.status_code == 200, adopted.text
    cover = adopted.json()["workspace"]["selected_cover"]
    original = c.get(cover["content_url"])
    assert original.status_code == 200

    new_text = "取下叶子后，这次纸上没有留下叶脉。"
    edit_block(c, url, "block-003", new_text)
    assert c.get(plan_url + "/cover-candidates").json()["cover_source_status"] == "source_changed"
    frozen = c.post(url + "/publication-revisions", headers={"Idempotency-Key": "freeze-edited-source"},
                    json={"expected_task_version": version(c, url)})
    assert frozen.status_code == 201, frozen.text

    revision_id = frozen.json()["revision"]["id"]
    bundle = c.get(f"/api/v1/publication-revisions/{revision_id}/bundle")
    assert bundle.status_code == 200, bundle.text
    with ZipFile(BytesIO(bundle.content)) as archive:
        assert new_text in archive.read("article.html").decode()
        assets = json.loads(archive.read("manifest.json"))["assets"]
        frozen_cover, = [asset for asset in assets if asset["asset_role"] == "cover"]
        assert frozen_cover["output_sha256"] == cover["output_sha256"]
        assert archive.read("assets/" + frozen_cover["relative_filename"]) == original.content


def test_no_warning_is_inferred_from_a_legacy_file_without_generation_metadata(client):
    c = client
    url, plan_url, _ = setup_article(c, CASES[0], with_concept=False)
    p = c.get(plan_url).json()["plan"]
    repo = c.app.state.repository
    candidate = repo.add_cover_candidate(
        task_id=url.rsplit("/", 1)[-1], plan_id=p["id"], source_type="ai_generated",
        source_resource_id=None, provider="test", model="legacy", provider_prompt="legacy",
        content=_png_bytes(), content_type="image/png", extension=".png", width=960, height=540,
        latency_ms=0, machine_checks={"file_valid": True},
    )
    switch = c.patch(plan_url + "/theme", json={
        "visual_system": "youth_campus", "expected_plan_revision": p["revision"],
    })
    assert switch.status_code == 200, switch.text
    ws = c.get(plan_url + "/cover-candidates").json()
    legacy, = ws["candidates"]
    assert legacy["id"] == candidate["id"] and "cover_source_status" not in ws
    assert "cover_concept_status" not in legacy and "cover_theme_mismatch" not in legacy
