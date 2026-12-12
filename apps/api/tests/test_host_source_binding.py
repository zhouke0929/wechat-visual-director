"""A host submits the exact article it read, not just plausible block numbers."""
import json

import pytest
from fastapi.testclient import TestClient

from visual_director.main import create_app


CHAIR = "爷爷把木椅挪到窗前。"
RAIN = "雨点落在河面上。"


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(str(tmp_path / "binding.db"))) as c:
        yield c


def read_article(c, text):
    task = c.post("/api/v1/article-tasks", files={
        "markdown_file": ("afternoon.md", f"# 午后\n\n{text}".encode(), "text/markdown"),
    }).json()["task"]
    url = f'/api/v1/article-tasks/{task["id"]}'
    response = c.get(url + "/editorial-brief/context").json()
    context = response["context"]
    block = context["planner_input"]["article"]["blocks"][1]
    assert block["block_id"] == "block-002" and block["content"] == text
    schema = context["json_schema"]
    assert "source_binding" in schema["required"]
    assert schema["properties"]["source_binding"]["const"] == context["source_binding"]
    return url, response["expected_task_version"], {
        "schema_version": "editorial_brief.v0.1", "source_binding": context["source_binding"],
        "article": {"article_type": context["planner_input"]["requested_article_type"], "audience": ["读者"],
                    "reader_task": "阅读午后随笔", "narrative": "按原稿顺序阅读。"},
        "art_direction": {"tone": ["清新"], "palette_roles": ["deep_navy", "warm_ivory"],
                          "style_family": "editorial_paper_cut", "avoid_recent_patterns": []},
        "sections": [], "image_intents": [], "facts_locked": True,
    }


def submit(c, url, version, brief):
    return c.post(url + "/generate-plans", json={
        "mode": "start", "planner": "host_agent", "expected_task_version": version, "editorial_brief": brief,
    })


def rejected(c, url, version, brief, field="source_binding"):
    before = c.get(url).json()
    failed = submit(c, url, version, brief)
    assert failed.status_code == 422, failed.text
    error = failed.json()["error"]
    assert error["code"] == "host_brief_invalid"
    assert error["details"]["issues"][0]["path"] == "editorial_brief." + field
    assert c.get(url).json() == before
    assert c.get(url + "/plans").json()["plans"] == []


@pytest.mark.parametrize("other_text", [RAIN, CHAIR])
def test_another_tasks_brief_fails_even_with_matching_title_ids_and_version(client, other_text):
    wood, version, brief = read_article(client, CHAIR)
    other, other_version, plain = read_article(client, other_text)
    assert wood != other and version == other_version
    brief["basic_roles"] = [{"block_id": "block-002", "role": "lead"}]
    brief["image_intents"] = [{
        "anchor_block_id": "block-002", "source_block_ids": ["block-002"],
        "purpose": "atmosphere", "necessity": "optional", "aspect_ratio": "16:9",
        "visual_metaphor": "爷爷把木椅挪到窗前", "forbidden_elements": ["text_in_model_image", "logo", "qr_code"],
    }]
    rejected(client, other, version, brief)
    rejected(client, other, version, {k: v for k, v in plain.items() if k != "source_binding"})
    assert submit(client, wood, version, brief).status_code == 202
    assert submit(client, other, version, plain).status_code == 202


def test_same_task_and_markdown_hash_cannot_mask_changed_effective_blocks(client):
    url, version, brief = read_article(client, CHAIR)
    # Simulate a saved override without relying on the independent version guard.
    db = client.app.state.repository.connection
    with db:
        db.execute("UPDATE tasks SET content_edits_json=? WHERE id=?",
                   (json.dumps({"revision": 1, "blocks": {"block-002": RAIN}}), url.split("/")[-1]))
    rejected(client, url, version, brief)
    current = client.get(url + "/editorial-brief/context").json()["context"]
    assert current["planner_input"]["article"]["blocks"][1]["content"] == RAIN
    assert current["source_binding"] != brief["source_binding"]


def test_unplanned_task_has_no_writable_editor(client):
    url, version, brief = read_article(client, CHAIR)
    editor = url + "/content-editor"
    before = client.get(url + "/editorial-brief/context").json()
    changed = client.patch(editor, json={
        "expected_revision": 0, "target": "block", "block_id": "block-002", "content": RAIN,
    })
    assert changed.status_code == client.get(editor).status_code == 409
    assert changed.json()["error"]["code"] == "plan_not_selected"
    assert client.get(url + "/editorial-brief/context").json() == before
    assert submit(client, url, version, brief).status_code == 202


def test_source_changes_during_render_roll_back_first_plan(client, monkeypatch):
    url, version, brief = read_article(client, CHAIR)
    repo = client.app.state.repository
    save = repo.save_first_plan

    def concurrent_change(task_id, *args, **kwargs):
        with repo.connection:
            repo.connection.execute("UPDATE tasks SET title=? WHERE id=?", ("雨中", task_id))
        return save(task_id, *args, **kwargs)

    monkeypatch.setattr(repo, "save_first_plan", concurrent_change)
    assert submit(client, url, version, brief).status_code == 409
    current = client.get(url + "/editorial-brief/context").json()
    assert current["expected_task_version"] == version
    assert current["context"]["source_binding"] != brief["source_binding"]
    assert client.get(url + "/plans").json()["plans"] == []


def test_matching_binding_does_not_waive_individual_source_checks(client):
    url, version, brief = read_article(client, RAIN)
    brief["image_intents"] = [{
        "anchor_block_id": "block-002", "source_block_ids": ["block-002", "block-999"],
        "purpose": "atmosphere", "necessity": "optional", "aspect_ratio": "16:9",
        "visual_metaphor": "雨中的河面", "forbidden_elements": ["text_in_model_image", "logo", "qr_code"],
    }]
    rejected(client, url, version, brief, "image_intents[0].source_block_ids")
