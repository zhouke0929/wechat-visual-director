"""A body image follows its own evidence, not the article or theme revision."""
import hashlib
import json
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from host_fixture import submit_fixture
from visual_director.image_intent import image_source_fingerprint
from visual_director.image_provider import MockImageProvider
from visual_director.main import create_app
from visual_director.parser import parse_markdown


CHAIR = "窗边摆着一把木椅。"
RAIN = "窗外下起了大雨。"


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(str(tmp_path / "scene.db"), image_provider=MockImageProvider())) as c:
        yield c


def article(c, *, steps=False, legacy=False):
    source = f"# 窗边\n\n{CHAIR}\n\n这是另一段。"
    if steps:
        source += "\n\n## 1. 维修\n\n1. 涂胶\n2. 夹紧"
    task = c.post("/api/v1/article-tasks", files={
        "markdown_file": ("window.md", source.encode(), "text/markdown")
    }).json()["task"]
    url = f'/api/v1/article-tasks/{task["id"]}'
    submitted = submit_fixture(c, url, task["version"])
    assert submitted.status_code == 202, submitted.text
    plan = c.get(url + "/plans").json()["plans"][0]
    if legacy:
        repo = c.app.state.repository
        old = repo.get_plan(task["id"], plan["id"])
        for slot in old["image_slots"]:
            slot.pop("source_fingerprint", None)
        with repo.connection:
            repo.connection.execute("UPDATE plans SET plan_json=? WHERE id=?", (json.dumps(old), old["id"]))
            repo.connection.execute("UPDATE plan_revisions SET plan_json=? WHERE plan_id=?", (json.dumps(old), old["id"]))
    return url, f'{url}/plans/{plan["id"]}'


def edit(c, url, block, content):
    editor = url + "/content-editor"
    result = c.patch(editor, json={
        "expected_revision": c.get(editor).json()["revision"], "target": "block",
        "block_id": block, "content": content,
    })
    assert result.status_code == 200, result.text


def returned(c, plan, req):
    data = BytesIO()
    Image.new("RGB", (480, 270)).save(data, format="PNG")
    return c.post(f'{plan}/image-slots/{req["image_slot_id"]}/host-import',
                  data={k: req[k] for k in ("request_id", "expected_plan_revision", "expected_image_revision")},
                  files={"image_file": ("scene.png", data.getvalue(), "image/png")})


def test_fingerprint_covers_all_declared_sources_not_just_the_anchor():
    slot = {"purpose": "atmosphere", "anchor_block_id": "block-003",
            "source_block_ids": ["block-002", "block-003"]}

    def digest(paragraph):
        parsed = parse_markdown(f"# 窗边\n\n{paragraph}\n\n走近看看。")
        return image_source_fingerprint(parsed, slot)

    assert digest(CHAIR) != digest(RAIN)


@pytest.mark.parametrize("legacy", [False, True])
def test_scene_edit_blocks_only_its_old_prompt_until_source_restored(client, legacy, monkeypatch):
    c = client
    url, plan = article(c, steps=True, legacy=legacy)
    context = plan + "/host-image-context"
    before = c.get(context).json()["requests"]
    info, scene = before
    edit(c, url, "block-003", "只改无关段。")
    assert c.get(context).json()["requests"] == before

    edit(c, url, "block-002", RAIN)
    updated = c.get(context).json()
    assert updated["requests"] == [info]
    assert updated["blocked_targets"][0]["reason"] == "image_slot_content_changed"
    assert returned(c, plan, scene).status_code == 409
    monkeypatch.setattr(c.app.state.image_provider, "generate", lambda **kw: pytest.fail("stale prompt"))
    direct = c.post(f'{plan}/image-slots/{scene["image_slot_id"]}/generate',
                    json={"expected_image_revision": scene["expected_image_revision"], "mode": "start"})
    assert direct.status_code == 409, direct.text
    received = returned(c, plan, info)
    assert received.status_code == 200, received.text
    state = received.json()["image_slot"]
    candidate, = state["candidates"]
    adopted = c.post(f'{plan}/image-slots/{info["image_slot_id"]}/candidates/{candidate["id"]}/accept',
                     json={"expected_image_revision": state["image_revision"], "text_verified": True})
    assert adopted.status_code == 200, adopted.text
    assert c.get(url + "/publication-readiness").json()["checks"]["image_slots_decided"] == "pass"
    edit(c, url, "block-002", CHAIR)
    restored = c.get(context).json()["requests"][1]
    assert restored["prompt"] == scene["prompt"]
    assert returned(c, plan, restored).status_code == 200


def test_author_can_reuse_a_scene_only_for_the_reviewed_text(client, monkeypatch):
    url, plan = article(client)
    slots = plan + "/image-slots"
    edit(client, url, "block-002", RAIN)
    shown = client.get(slots).json()["items"][0]
    endpoint = f'{slots}/{shown["image_slot_id"]}/generate'
    request = {"mode": "start", "expected_image_revision": shown["state"]["image_revision"],
               "reuse_scene_for_source": shown["current_source_fingerprint"]}
    calls = []
    generate = client.app.state.image_provider.generate

    def record(**kwargs):
        calls.append(kwargs["prompt"])
        return generate(**kwargs)

    monkeypatch.setattr(client.app.state.image_provider, "generate", record)
    edit(client, url, "block-002", "窗外又放晴了。")
    assert client.post(endpoint, json=request).status_code == 409
    assert not calls
    current = client.get(slots).json()["items"][0]
    request["reuse_scene_for_source"] = current["current_source_fingerprint"]
    edit(client, url, "block-003", "改动不相干的句子。")
    result = client.post(endpoint, json=request)
    assert result.status_code == 200, result.text
    assert len(calls) == 1 and shown["visual_intent"]["subject"] in calls[0]
    item = client.get(slots).json()["items"][0]
    assert item["state"]["candidates"][0]["source_status"] == "current"
    assert item["state"]["selected_candidate_id"] is None
    assert not client.get(plan + "/host-image-context").json()["requests"]


def test_legacy_request_and_layout_restore_preserve_first_edit_binding(client):
    url, plan = article(client, legacy=True)
    context = plan + "/host-image-context"
    initial = client.get(context).json()
    scene, = initial["requests"]
    seed = "|".join([initial["task_id"], initial["plan_id"], scene["image_slot_id"], "1", "1", scene["prompt_sha256"]])
    assert scene["request_id"] == hashlib.sha256(seed.encode()).hexdigest()[:24]
    current = client.get(plan).json()["plan"]
    assert "source_fingerprint" not in current["image_slots"][0]
    theme = "pop_poster" if current["visual_system"] != "pop_poster" else "light_reading"
    switched = client.patch(plan + "/theme", json={"expected_plan_revision": 1, "visual_system": theme})
    assert switched.status_code == 200, switched.text
    edit(client, url, "block-002", RAIN)
    assert returned(client, plan, scene).status_code == 409
    restored = client.post(plan + "/revisions/1/restore", json={"expected_plan_revision": 2})
    assert restored.status_code == 200, restored.text
    assert not client.get(context).json()["requests"]
    edit(client, url, "block-002", CHAIR)
    assert client.get(context).json()["requests"][0]["prompt"] == scene["prompt"]


def test_stale_scene_without_any_image_does_not_block_text_delivery(client):
    url, plan = article(client)
    edit(client, url, "block-002", RAIN)
    check = client.get(url + "/publication-readiness").json()
    assert check["checks"]["image_slots_decided"] == "pass"
    assert not client.get(plan + "/host-image-context").json()["requests"]


def test_cover_without_its_own_scene_cannot_borrow_a_stale_scene(client):
    url, plan = article(client)
    context = plan + "/host-image-context?asset_type=cover"
    before, = client.get(context).json()["requests"]
    assert "编辑桌上的稿纸与标记" in before["prompt"]
    edit(client, url, "block-002", RAIN)
    now, = client.get(context).json()["requests"]
    assert "编辑桌上的稿纸与标记" not in now["prompt"]
    assert "Scene: 窗边." in now["prompt"]
    stale = client.post(plan + "/cover-candidates/host-import",
                        data={k: before[k] for k in ("request_id", "expected_plan_revision",
                                                      "expected_cover_candidate_count")},
                        files={"image_file": ("stale.png", b"should not be read", "image/png")})
    assert stale.status_code == 409
    edit(client, url, "block-002", CHAIR)
    assert client.get(context).json()["requests"] == [before]


def test_scene_candidates_retain_explicit_author_choice_after_source_and_theme_changes(client):
    c = client
    url, plan = article(c)
    request, = c.get(plan + "/host-image-context").json()["requests"]
    selected_theme = c.get(plan).json()["plan"]["visual_system"]
    theme = "pop_poster" if selected_theme != "pop_poster" else "light_reading"
    switched = c.patch(plan + "/theme", json={
        "expected_plan_revision": request["expected_plan_revision"], "visual_system": theme,
    })
    assert switched.status_code == 200, switched.text
    saved = returned(c, plan, request)
    assert saved.status_code == 200, saved.text
    state = saved.json()["image_slot"]
    candidate = state["candidates"][0]
    assert not state["selected_candidate_id"]
    edit(c, url, "block-002", RAIN)
    item, = c.get(plan + "/image-slots").json()["items"]
    assert item["source_status"] == "source_changed"
    assert item["state"]["candidates"][0]["source_status"] == "source_changed"
    accepted = c.post(f'{plan}/image-slots/{item["image_slot_id"]}/candidates/{candidate["id"]}/accept',
                      json={"expected_image_revision": state["image_revision"]})
    assert accepted.status_code == 200, accepted.text
    edit(c, url, "block-002", "雨已经停了。")
    item, = c.get(plan + "/image-slots").json()["items"]
    assert item["state"]["selected_candidate_id"] == candidate["id"]
    assert c.get(url + "/publication-readiness").json()["checks"]["image_slots_decided"] == "pass"


def test_infographic_source_changed_with_identical_prompt_invalidates_request(client):
    url, plan = article(client, steps=True)
    context = plan + "/host-image-context"
    info, scene = client.get(context).json()["requests"]
    # The displayed title strips the numbered prefix; source identity must not.
    edit(client, url, "block-004", "2. 维修")
    fresh, same_scene = client.get(context).json()["requests"]
    assert scene == same_scene
    assert info["prompt"] == fresh["prompt"]
    assert info["request_id"] != fresh["request_id"]
    assert returned(client, plan, info).status_code == 409
    assert returned(client, plan, fresh).status_code == 200
