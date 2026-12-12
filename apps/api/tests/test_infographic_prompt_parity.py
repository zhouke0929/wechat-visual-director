"""Compare the host's issued text with the actual in-process image API call."""
import re
from io import BytesIO
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from visual_director.image_provider import MockImageProvider


TITLE = "2026 年参观须知与客流"
ROWS = [
    "请勿携带宠物。门口设有寄存柜。",
    "免费开放仅限周末。",
    "每日 09:30 至 17:00 开馆。",
    "月客流量增长至 2.5 万人。",
    "周末客流量增长了 12%。",
]
LABELS = ["请勿携带宠物", "免费开放仅限周末", "每日 09:30 至 17:00 开馆", "月客流量增长至 2.5 万人", "周末客流量增长了 12%"]


@pytest.fixture
def client(tmp_path, monkeypatch):
    # main also constructs a default app at import time.
    monkeypatch.setenv("VISUAL_DIRECTOR_DB", str(tmp_path / "default.db"))
    monkeypatch.setenv("VISUAL_DIRECTOR_ENV_FILE", str(tmp_path / ".env"))
    from visual_director.main import create_app

    provider = MockImageProvider()
    provider.generate = Mock(wraps=provider.generate)
    app = create_app(str(tmp_path / "parity.db"), image_provider=provider)
    with TestClient(app) as c:
        yield c
    app.state.repository.connection.close()


def _plan(client, count, *, objective=None):
    source = f"# 博物馆开放日\n\n## {TITLE}\n\n" + "\n".join("- " + row for row in ROWS[:count])
    task = client.post("/api/v1/article-tasks", files={
        "markdown_file": ("museum.md", source.encode(), "text/markdown"),
    }).json()["task"]
    url = f'/api/v1/article-tasks/{task["id"]}'
    context = client.get(url + "/editorial-brief/context").json()["context"]
    brief = {
        "source_binding": context["source_binding"],
        "schema_version": "editorial_brief.v0.1", "facts_locked": True, "sections": [],
        "article": {"article_type": context["planner_input"]["requested_article_type"],
                    "audience": ["游客"], "reader_task": "了解博物馆开放日", "narrative": "先看入馆要求，再看客流。"},
        "art_direction": {"tone": ["清晰"], "palette_roles": ["deep_navy", "warm_ivory"],
                          "style_family": "editorial_paper_cut", "avoid_recent_patterns": []},
        "image_intents": [{
            "anchor_block_id": "block-003", "source_block_ids": ["block-002", "block-003"],
            "purpose": "structured_infographic", "necessity": "optional", "aspect_ratio": "4:3",
            "visual_metaphor": "博物馆入口的展览导览牌", "visual_role": "explain_framework",
            "display_labels": LABELS[:count], "forbidden_elements": ["qr_code", "logo", "text_in_model_image"],
        }],
    }
    if objective:
        brief["image_intents"][0]["learning_objective"] = objective
    submitted = client.post(url + "/generate-plans", json={
        "mode": "start", "expected_task_version": task["version"], "planner": "host_agent", "editorial_brief": brief,
    })
    assert submitted.status_code == 202, submitted.text
    plan, = client.get(url + "/plans").json()["plans"]
    slot, = plan["image_slots"]
    assert slot["visual_intent"]["fact_anchors"] == ROWS[:count]
    assert slot["visual_intent"]["visual_grammar"]["display_labels"] == LABELS[:count]
    plan_url = f'{url}/plans/{plan["id"]}'
    return url, plan_url, f'{plan_url}/image-slots/{slot["image_slot_id"]}'


def _request(client, plan):
    context = client.get(plan + "/host-image-context").json()
    assert not context["blocked_targets"], context
    issued, = context["requests"]
    return issued


def _assert_text(prompt, title, labels):
    assert f'标题“{title}”' in prompt
    assert re.findall(r'(\d+)\.“([^”]+)”', prompt) == [
        (str(index), text) for index, text in enumerate(labels, start=1)
    ]


def _generate(client, slot, issued, title, labels):
    _assert_text(issued["prompt"], title, labels)
    assert issued["locked_copy"] == [title, *labels]
    generate = client.app.state.image_provider.generate
    generate.reset_mock()
    result = client.post(slot + "/generate", json={
        "mode": "regenerate" if issued["existing_candidate_count"] else "start",
        "expected_image_revision": issued["expected_image_revision"],
    })
    assert result.status_code == 200, result.text
    generate.assert_called_once()
    prompt = generate.call_args.kwargs["prompt"]
    _assert_text(prompt, title, labels)
    candidate = result.json()["image_slot"]["candidates"][-1]
    assert candidate["provider_prompt"] == prompt
    checks = candidate["machine_checks"]
    assert checks["locked_copy"] == issued["locked_copy"]
    assert checks["bound_source_sha256"] == issued["bound_source_sha256"]
    return candidate


@pytest.mark.parametrize("count", [2, 3, 4, 5])
@pytest.mark.parametrize("protocol", ["openai", "ark"])
def test_both_prompt_profiles_send_all_host_labels_in_order(client, count, protocol):
    client.app.state.image_provider.protocol = protocol
    _, plan, slot = _plan(client, count)
    issued = _request(client, plan)
    candidate = _generate(client, slot, issued, TITLE, LABELS[:count])
    # The Ark template differs from the host's generic one; its copy must not.
    assert (candidate["provider_prompt"] == issued["prompt"]) == (protocol == "openai")


def _return_image(client, slot, issued):
    image = BytesIO()
    Image.new("RGB", (480, 360)).save(image, "PNG")
    return client.post(slot + "/host-import", data={
        key: issued[key] for key in ("request_id", "expected_plan_revision", "expected_image_revision")
    }, files={"image_file": ("museum.png", image.getvalue(), "image/png")})


def _edit(client, url, block, content):
    editor = url + "/content-editor"
    result = client.patch(editor, json={
        "expected_revision": client.get(editor).json()["revision"],
        "target": "block", "block_id": block, "content": content,
    })
    assert result.status_code == 200, result.text


def test_theme_switch_keeps_issued_host_copy_and_new_api_copy(client):
    _, plan, slot = _plan(client, 5)
    before = _request(client, plan)
    _assert_text(before["prompt"], TITLE, LABELS)
    original = client.get(plan).json()["plan"]["visual_system"]
    theme = "toy_storybook" if original != "toy_storybook" else "structured_grid"
    switched = client.patch(plan + "/theme", json={
        "expected_plan_revision": before["expected_plan_revision"], "visual_system": theme,
    })
    assert switched.status_code == 200, switched.text
    client.app.state.image_provider.generate.assert_not_called()

    returned = _return_image(client, slot, before)
    assert returned.status_code == 200, returned.text
    previous, = returned.json()["image_slot"]["candidates"]
    checks = previous["machine_checks"]
    assert checks["art_direction_snapshot"]["visual_system"] == original
    assert checks["locked_copy"] == [TITLE, *LABELS]
    after = _request(client, plan)
    assert after["bound_source_sha256"] == checks["bound_source_sha256"]
    current = _generate(client, slot, after, TITLE, LABELS)
    assert current["machine_checks"]["art_direction_snapshot"]["visual_system"] == theme


def test_edited_rule_rejects_old_result_and_candidate_rebinds_only_changed_copy(client):
    url, plan, slot = _plan(client, 5)
    candidate = _generate(client, slot, _request(client, plan), TITLE, LABELS)
    pending = _request(client, plan)
    changed = "免费开放仅限周六上午，周日不开放。"
    _edit(client, url, "block-003", [ROWS[0], changed, *ROWS[2:]])
    fresh = _request(client, plan)
    assert fresh["expected_image_revision"] == pending["expected_image_revision"]
    assert fresh["bound_source_sha256"] != pending["bound_source_sha256"]
    assert _return_image(client, slot, pending).status_code == 409
    refused = client.post(f'{slot}/candidates/{candidate["id"]}/accept', json={
        "expected_image_revision": fresh["expected_image_revision"], "text_verified": True,
    })
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "image_slot_content_changed"
    _generate(client, slot, fresh, TITLE, [LABELS[0], changed, *LABELS[2:]])


def test_heading_edit_does_not_leak_the_old_year_into_the_prompt(client):
    url, plan, slot = _plan(client, 2)
    current = "2027 年参观须知与客流"
    _edit(client, url, "block-002", current)
    issued = _request(client, plan)
    candidate = _generate(client, slot, issued, current, LABELS[:2])
    assert "2026" not in issued["prompt"]
    assert "2026" not in candidate["provider_prompt"]


def test_heading_edit_keeps_a_host_written_reading_goal(client):
    goal = "帮助访客区分入园规则与免费时段"
    url, plan, _ = _plan(client, 2, objective=goal)
    _edit(client, url, "block-002", "最新参观安排")
    assert goal in _request(client, plan)["prompt"]


def test_repair_only_the_failed_node_on_the_same_unmodified_task(client):
    from test_agent_image_authority import IMAGE, authored_brief

    source = "# 游览须知\n\n先确认开放条件。\n\n1. 请勿携带宠物\n2. 免费开放仅限周末"
    task = client.post("/api/v1/article-tasks", files={
        "markdown_file": ("visit.md", source.encode(), "text/markdown"),
    }).json()["task"]
    url = f'/api/v1/article-tasks/{task["id"]}'
    context = client.get(url + "/editorial-brief/context").json()["context"]
    brief = authored_brief([{**IMAGE, "anchor_block_id": "block-003", "source_block_ids": ["block-003"],
                             "display_labels": ["请勿携带宠物", "免费开放"]}])
    brief["article"]["article_type"] = context["planner_input"]["requested_article_type"]
    brief["source_binding"] = context["source_binding"]
    brief["basic_roles"] = [{"block_id": "block-002", "role": "lead"}]
    payload = {"mode": "start", "expected_task_version": task["version"], "editorial_brief": brief}
    before = client.get(url).json()
    refused = client.post(url + "/generate-plans", json=payload)
    assert refused.status_code == 422, refused.text
    error = refused.json()["error"]
    assert error["code"] == "host_brief_invalid"
    assert error["details"]["issues"][0]["path"] == "editorial_brief.image_intents[0].display_labels[1]"
    assert client.get(url).json() == before
    assert client.get(url + "/plans").json()["plans"] == []
    brief["image_intents"][0]["display_labels"][1] = "免费开放仅限周末"
    fixed = client.post(url + "/generate-plans", json=payload)
    assert fixed.status_code == 202, fixed.text
    accepted = fixed.json()["accepted_decisions"]
    assert accepted["basic_roles"] == {"block-002": "lead"}
    assert accepted["images"][0]["display_labels"] == ["请勿携带宠物", "免费开放仅限周末"]
    client.app.state.image_provider.generate.assert_not_called()
