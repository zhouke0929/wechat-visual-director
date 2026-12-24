"""An image belongs to an occurrence in the source, not a unique filename or digest."""

import base64
import hashlib
import json
import re
from io import BytesIO

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from PIL import Image

from host_fixture import bind_brief
from test_agent_image_authority import authored_brief
from visual_director.brief_errors import BriefDecisionError
from visual_director.editorial_brief import normalize_editorial_brief_for_article
from visual_director.image_provider import MockImageProvider
from visual_director.main import create_app
from visual_director.parser import parse_markdown
from visual_director.preflight import run_preflight


def test_import_preserves_caption_source_and_order_without_exposing_paths():
    source = (
        "# 修理记录\n\n![现场](images/样本(1).png)\n\n在 `GUI` 中点击 ![方向](a.png) "
        "看 ![细节](./b(2).png) 之后收尾。\n\n![重用][a]\n\n[a]: a.png"
    )
    result = run_preflight(source)
    assert result.report.planning_allowed
    assert [b.content if b.type != "image_reference" else (b.content["alt"], b.content["source"])
            for b in result.parsed.blocks] == [
        "修理记录", ("现场", "images/样本(1).png"), "在 `GUI` 中点击", ("方向", "a.png"),
        "看", ("细节", "./b(2).png"), "之后收尾。", ("重用", "a.png"),
    ]
    assert [f.block_id for f in result.report.findings if f.code == "source_image_requires_import"] == [
        "block-002", "block-004", "block-006", "block-008"
    ]
    replay = run_preflight(result.normalized_markdown, promote_images=False)
    assert replay.parsed.blocks == result.parsed.blocks


@pytest.mark.parametrize("line", [
    "1. ![步骤](local.png)", "- 现场 ![示例](local.png)", "> ![原图](local.png)",
    "| 甲 | ![图](local.png) |", "![图][未知]", "![图](local(1).png", "![图]()",
    "[![图](photo.png)](./local.png)", "![图][照片]\n\n[照片]: <./相片 (1).png>\n\n[另见][照片]",
])
def test_ambiguous_images_return_the_block_to_the_agent(line):
    result = run_preflight(f"# 修理记录\n\n正文。\n\n{line}")
    assert not result.report.planning_allowed and not result.report.draft_creation_allowed
    assert any("独立图块" in f.message and f.block_id == "block-003" for f in result.report.findings)


def test_inline_image_not_confused_with_examples():
    result = run_preflight(
        "# 演示\n\n例：`![图](example.png)`，另见 ![真图](actual.png)\n\n~~~\n![示范](code.png)\n~~~"
    )
    assert result.report.planning_allowed
    assert [b.content["source"] for b in result.parsed.blocks if b.type == "image_reference"] == ["actual.png"]


@pytest.mark.parametrize("version", [1, 2])
def test_legacy_image_locations_stay_stable_and_unbound_paths_must_be_fixed(version):
    old = "# 标题\n\n原来的一段\n![原图](a(1).png)\n仍在这一段。\n\n![独立图](b.png)"
    result = run_preflight(old, promote_images=False, source_parser_version=version)
    assert [(b.id, b.type) for b in result.parsed.blocks] == [
        ("block-001", "heading"), ("block-002", "paragraph"), ("block-003", "image_reference")
    ]
    assert [f.block_id for f in result.report.findings if f.code == "unbound_image_reference"] == ["block-002"]
    assert not result.report.planning_allowed and result.normalized_markdown == old


def test_repeated_adjacent_images_stay_distinct_even_with_one_reference():
    result = run_preflight("# 双图\n\n![图一](a(1).png)![图二](a(1).png)\n\n收尾。")
    assert result.report.planning_allowed
    assert [(b.content["alt"], b.content["source"]) for b in result.parsed.blocks if b.type == "image_reference"] == [
        ("图一", "a(1).png"), ("图二", "a(1).png")
    ]


@pytest.mark.parametrize(("source", "alt", "path"), [
    ('![截图](foo(1).png "标题")', "截图", "foo(1).png"),
    ("![](照片 2 (3).png '书架（局部）')", "书架（局部）", "照片 2 (3).png"),
    ('![](<示例 (1).png> "图注 )")', "图注 )", "示例 (1).png"),
    ('![][P]\n\n[p]: <相片 (1).png> "标题"', "标题", "相片 (1).png"),
    ("![说明][图]\n\n[图]: 目录 2/截图(2).png '局部'", "说明", "目录 2/截图(2).png"),
])
def test_optional_image_title_is_not_part_of_the_path(source, alt, path):
    result = run_preflight("# 图稿\n\n" + source)
    assert result.report.planning_allowed
    heading, image = result.parsed.blocks
    assert image.type == "image_reference" and image.content == {"alt": alt, "source": path, "placeholder": False}


SOURCE = (
    "# 现场记录\n\n先观察木椅。\n\n![上午](chair.png)\n\n修理前椅腿松动。\n\n修理后椅腿牢固。"
    "\n\n![下午](chair.png)\n\n收拾工具。"
)


def _brief():
    brief = authored_brief([
        {"anchor_block_id": anchor, "source_block_ids": [anchor], "purpose": "atmosphere",
         "necessity": "recommended", "aspect_ratio": "4:3", "visual_metaphor": "木工与他的木椅"}
        for anchor in ("block-001", "block-002", "block-005")
    ])
    brief["sections"] = [
        {"source_block_ids": ["block-004", "block-005"], "semantic_role": "comparison",
         "component_intent": "comparison_card", "visual_priority": "high", "reasoning": "展示修理前后"}
    ]
    return brief


def test_component_interior_requires_a_new_anchor_before_generation():
    brief = _brief()
    brief["image_intents"][-1].update(anchor_block_id="block-004", source_block_ids=["block-004"])
    with pytest.raises(BriefDecisionError) as exc:
        normalize_editorial_brief_for_article(brief, parse_markdown(SOURCE))
    assert exc.value.path == "image_intents[2].anchor_block_id"
    brief["image_intents"][-1]["source_block_ids"].append("block-005")
    normalized, changes = normalize_editorial_brief_for_article(brief, parse_markdown(SOURCE))
    assert normalized.image_intents[-1].anchor_block_id == "block-005"
    assert changes[-1]["code"] == "image_anchor_moved_after_component"


def _png(color, size=(480, 360)):
    image = BytesIO()
    Image.new("RGB", size, color).save(image, "PNG")
    return {"image_file": ("photo.png", image.getvalue(), "image/png")}


@pytest.fixture
def illustrated(tmp_path, request):
    with TestClient(create_app(str(tmp_path / "images.db"), image_provider=MockImageProvider())) as client:
        task = client.post("/api/v1/article-tasks", files={
            "markdown_file": ("note.md", getattr(request, "param", SOURCE).encode(), "text/markdown")
        }).json()["task"]
        url = f'/api/v1/article-tasks/{task["id"]}'
        for block in (None, "block-003", "block-006"):
            code = "source_image_requires_import" if block else "missing_cover"
            upload = client.post(f"{url}/preflight/findings/{code}/replace-asset",
                                 data={"expected_task_version": task["version"], "block_id": block or ""},
                                 files=_png("orange") if block else _png("grey", (1080, 864)))
            assert upload.status_code == 200, upload.text
            task = upload.json()["task"]

        brief = _brief()
        brief["article"]["article_type"] = task["article_type"]
        started = client.post(f"{url}/generate-plans", json={
            "mode": "start", "expected_task_version": task["version"], "planner": "host_agent",
            "editorial_brief": bind_brief(client, url, brief),
        })
        assert started.status_code == 202, started.text
        plan, = client.get(url + "/plans").json()["plans"]
        plan_url = f'{url}/plans/{plan["id"]}'
        if plan["visual_system"] != "toy_storybook":
            switch = client.patch(plan_url + "/theme", json={
                "visual_system": "toy_storybook", "expected_plan_revision": plan["revision"]
            })
            assert switch.status_code == 200, switch.text
            plan = client.get(plan_url).json()["plan"]

        def decide(n, color):
            slot = client.get(f"{plan_url}/image-slots").json()["items"][n]
            endpoint = f'{plan_url}/image-slots/{slot["image_slot_id"]}'
            data = {"expected_image_revision": slot["state"]["image_revision"]}
            if color == "generate":
                generated = client.post(endpoint + "/generate", json={**data, "mode": "start"})
                assert generated.status_code == 200, generated.text
                state = generated.json()["image_slot"]
                candidate, = state["candidates"]
                result = client.post(f'{endpoint}/candidates/{candidate["id"]}/accept',
                                     json={"expected_image_revision": state["image_revision"]})
            elif color:
                result = client.post(endpoint + "/replace", data=data, files=_png(color))
            else:
                result = client.post(endpoint + "/skip", json=data)
            assert result.status_code == 200, result.text
            state = result.json()["image_slot"]
            if color:
                return next(c["output_sha256"] for c in state["candidates"] if c["id"] == state["selected_candidate_id"])

        def copy():
            return client.get(url + "/clipboard", headers={"X-Local-Intent": "local-operator"},
                              params={"plan_id": plan["id"], "plan_revision": plan["revision"], "content_revision": 0})

        def freeze():
            return client.post(url + "/publication-revisions", headers={"Idempotency-Key": "freeze-images"},
                               json={"expected_task_version": client.get(url).json()["task"]["version"]})

        original, repeated = [a["output_sha256"] for a in client.app.state.repository.list_preflight_asset_replacements(
            task["id"]) if a["asset_role"] == "body_image"]
        assert original == repeated
        expected = {
            "image-slot-001": decide(0, "generate"), "image-slot-002": decide(1, "green"),
            "block-003": original, "image-slot-003": decide(2, "blue"), "block-006": repeated,
        }
        yield client, plan["preview_artifact_id"], expected, decide, copy, freeze


def _check_document(client, markup, expected):
    main = BeautifulSoup(markup, "html.parser").main
    positions = []
    for node in main.find_all(recursive=False):
        if node.get("id") in expected:
            positions.append(node["id"])
        elif node.get_text(strip=True):
            positions.append(node.get_text(strip=True))
    assert [node["id"] for node in main.select(".image-slot-anchor, .source-image-anchor")] == list(expected)
    assert positions.index("image-slot-001") < positions.index("先观察木椅。") < positions.index("block-003")
    if "image-slot-002" in expected:
        assert positions.index("先观察木椅。") < positions.index("image-slot-002") < positions.index("block-003")
    comparison = next(i for i, text in enumerate(positions) if "椅腿松动" in text and "椅腿牢固" in text)
    assert positions.index("block-003") < comparison < positions.index("image-slot-003")
    assert positions.index("image-slot-003") < positions.index("block-006") < positions.index("收拾工具。")
    assert [n.get_text(strip=True) for n in main.select(".source-image-anchor")] == ["上午", "下午"]
    assert "chair.png" not in markup
    for key, digest in expected.items():
        img, = main.find(id=key).select('img[data-theme-media="true"]')
        src = img["src"]
        data = base64.b64decode(src.partition(",")[2]) if src.startswith("data:") else client.get(src).content
        assert hashlib.sha256(data).hexdigest() == digest


def test_source_and_selected_occurrences_match_preview_copy_and_freeze(illustrated):
    client, artifact, expected, decide, copy, freeze = illustrated
    preview = f"/api/v1/render-artifacts/{artifact}/content"
    _check_document(client, client.get(preview).text, expected)
    _check_document(client, copy().json()["html"], expected)
    expected["image-slot-001"] = decide(0, "purple")
    decide(1, None)
    del expected["image-slot-002"]
    _check_document(client, client.get(preview).text, expected)
    _check_document(client, copy().json()["html"], expected)
    frozen = freeze()
    assert frozen.status_code == 201, frozen.text
    revision = "/api/v1/publication-revisions/" + frozen.json()["revision"]["id"]
    _check_document(client, client.get(revision + "/content").text, expected)
    _check_document(client, client.get(revision + "/clipboard").json()["html"], expected)


@pytest.mark.parametrize("damage", ["missing", "duplicate", "wrong_position", "reversed"])
def test_damaged_cached_preview_cannot_silently_lose_or_move_adopted_images(illustrated, damage):
    client, artifact, _, _, copy, freeze = illustrated
    repo = client.app.state.repository
    markup = repo.get_artifact(artifact)
    section = re.search(r'<section id="image-slot-002".*?</section>', markup, re.S)[0]
    source = re.search(r'<section id="block-003".*?</section>', markup, re.S)[0]
    if damage == "missing":
        markup = markup.replace(section, "")
    elif damage == "duplicate":
        markup = markup.replace(section, section * 2)
    elif damage == "wrong_position":
        # Same image order and count, but the second image moves across a paragraph.
        markup = markup.replace(section, "")
        pos = markup.rindex("<", 0, markup.index('data-editor-block-ids="block-002"'))
        markup = markup[:pos] + section + markup[pos:]
    else:
        markup = markup.replace(section, "").replace(source, source + section)
    with repo.connection:
        repo.connection.execute("UPDATE artifacts SET html = ? WHERE id = ?", (markup, artifact))
    _assert_blocked(client, artifact, copy, freeze)


def _assert_blocked(client, artifact, copy, freeze):
    preview = client.get(f"/api/v1/render-artifacts/{artifact}/content")
    assert preview.status_code == 409 and "text/html" in preview.headers["content-type"]
    assert "图片" in BeautifulSoup(preview.text, "html.parser").get_text()
    for response in [copy(), freeze()]:
        assert response.status_code == 409
        assert "html" not in response.json()


def test_old_title_image_can_be_restored_explicitly_without_regeneration(illustrated):
    client, artifact, expected, _, copy, freeze = illustrated
    repo = client.app.state.repository
    record = repo.get_artifact_record(artifact)
    tid, pid = record["task_id"], record["plan_id"]
    url = f"/api/v1/article-tasks/{tid}/plans/{pid}"
    plan = repo.get_plan(tid, pid)
    plan["renderer_version"] = "preview_renderer.v0.21.9-official-step-hierarchy"
    markup = re.sub(r'<section id="image-slot-001".*?</section>', "", record["html"], flags=re.S)
    with repo.connection:
        repo.connection.execute("UPDATE plans SET plan_json=? WHERE id=?", (json.dumps(plan), pid))
        repo.connection.execute("UPDATE artifacts SET html=? WHERE id=?", (markup, artifact))
        summary = repo.get_task(tid)["input_summary"]
        summary["source_parser_version"] = 2
        repo.connection.execute("UPDATE tasks SET input_summary_json=? WHERE id=?", (json.dumps(summary), tid))
    _assert_blocked(client, artifact, copy, freeze)
    assert client.get(f"/api/v1/article-tasks/{tid}/plans").json()["plans"][0]["render_refresh_available"]
    refreshed = client.patch(url + "/theme", json={
        "visual_system": plan["visual_system"], "expected_plan_revision": plan["revision"], "refresh_current": True,
    })
    assert refreshed.status_code == 200, refreshed.text
    data = refreshed.json()
    assert not data["planner_called"] and not data["images_regenerated"]
    assert not data["plan"]["render_refresh_available"]
    _check_document(client, client.get(data["preview_url"]).text, expected)


@pytest.mark.parametrize("target", ["source", "adopted"])
def test_changed_asset_bytes_are_not_delivered(illustrated, monkeypatch, target):
    client, artifact, _, _, copy, freeze = illustrated
    repo = client.app.state.repository
    record = repo.get_artifact_record(artifact)
    cover = next(item for item in repo.list_preflight_asset_replacements(record["task_id"])
                 if item["asset_role"] == "cover")
    different_file = repo.get_preflight_asset(cover["id"])
    method = "get_preflight_asset" if target == "source" else "get_image_candidate_asset"
    monkeypatch.setattr(repo, method, lambda _: different_file)
    _assert_blocked(client, artifact, copy, freeze)
