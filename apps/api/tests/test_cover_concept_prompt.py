"""Both generators honor the first-pass scene; local source quotations never become image copy."""
import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from test_api_workflow import _png_bytes
from visual_director.component_catalog import VISUAL_SYSTEM_ORDER
from visual_director.cover_generation import build_cover_brief, build_host_cover_request
from visual_director.image_provider import MockImageProvider, build_cover_prompt
from visual_director.main import create_app
from visual_director.visual_dna import resolve_article_image_direction


TITLE = "相同的观察记录"
ORIGINAL = "上层纸面留下了花瓣的蓝斑，下层纸面仍是白色。"
SCENE = "一只手揭起带着蓝点的纸，下面露出尚未染色的纸页。"
CONCEPT = {"scene": SCENE, "source_refs": [{"block_id": "block-002", "quote": ORIGINAL}]}
OTHER = {**CONCEPT, "scene": "两张纸被木夹悬起，其中一张透出花影，另一张洁白。"}
SLOT_SCENE = "一枚银色放大镜压住孔雀蓝布料"
NARRATIVE = "用橘色瓶塞标记每一次观察"
READER_TASK = "比较六枚松果的大小"
EDITED = "重新试验后，上下两层纸都染上了颜色。"


@pytest.mark.parametrize("profile", ["generic", "seedream"])
def test_complete_scene_not_source_or_surrounding_metadata_for_every_official_theme(profile):
    # Use the full input budget, with the meaningful ending beyond the old 90-char cut.
    scene = ("折纸桌面上留出空白，" * 12)[:108].ljust(108, " ") + "蓝色花影只留在最上面一层"
    assert 110 < len(scene) <= 120
    task = {"title": TITLE, "article_type": "viewpoint_trend"}
    for theme in VISUAL_SYSTEM_ORDER:
        plan = {"cover_concept": {**CONCEPT, "scene": scene}, "image_slots": [], "visual_system": theme,
                "image_art_direction": resolve_article_image_direction(visual_system=theme, article_type="viewpoint_trend"),
                "editorial_narrative": "这是不应外发的编辑叙事。"}
        brief = build_cover_brief(task, plan, reuse_sources=[])
        prompt = build_cover_prompt(brief, prompt_profile=profile)
        assert len(prompt) <= 1000 and scene in prompt
        assert ORIGINAL not in prompt and TITLE not in prompt and plan["editorial_narrative"] not in prompt
        assert ("no text" in prompt if profile == "generic" else "不出现文字" in prompt)


def test_no_concept_retains_the_historical_host_request_format():
    task = {"title": TITLE, "article_type": "viewpoint_trend"}
    brief = build_cover_brief(task, {}, reuse_sources=[])
    request = build_host_cover_request("t", "p", 3, brief, 2)
    old_id = hashlib.sha256(f"t|p|cover|3|2|{request['prompt_sha256']}".encode()).hexdigest()[:24]
    assert request["request_id"] == old_id and "cover_concept_sha256" not in request
    assert f"Scene: {TITLE}." in request["prompt"] and "Mood, never copy:" in request["prompt"]


def _prepare(client, *, add_slot=False, with_concept=True):
    md = f"# {TITLE}\n\n{ORIGINAL}\n\n![晾干后的样本](./sample.png)\n\n记录完毕，把画架搬回屋内。"
    created = client.post("/api/v1/article-tasks", files={"markdown_file": ("observation.md", md.encode(), "text/markdown")})
    task = created.json()["task"]
    url = f"/api/v1/article-tasks/{task['id']}"
    fixture = Path(__file__).resolve().parents[3] / "samples/showcase/brief-01-campus-project-portfolio.json"
    brief = json.loads(fixture.read_text(encoding="utf-8"))
    atmosphere = {**brief["image_intents"][1], "anchor_block_id": "block-002",
                  "source_block_ids": ["block-002"], "visual_metaphor": SLOT_SCENE}
    brief.update(sections=[], image_intents=[atmosphere] if add_slot else [])
    if with_concept:
        brief["cover_concept"] = CONCEPT
    brief["article"].update(narrative=NARRATIVE, reader_task=READER_TASK)
    context = client.get(url + "/editorial-brief/context").json()["context"]
    brief["article"]["article_type"] = context["planner_input"]["requested_article_type"]
    brief["source_binding"] = context["source_binding"]
    planned = client.post(url + "/generate-plans", json={"mode": "start", "expected_task_version": task["version"],
                                                        "editorial_brief": brief})
    assert planned.status_code == 202, planned.text
    plan, = client.get(url + "/plans").json()["plans"]
    assert bool(plan["image_slots"]) is add_slot
    return url, url + "/plans/" + plan["id"], plan["revision"]


def _revise(client, url, revision, concept):
    resp = client.patch(url + "/cover-concept", json={"expected_plan_revision": revision, "cover_concept": concept})
    assert resp.status_code == 200, resp.text
    return resp.json()["plan_revision"]


def _import(client, url, req):
    return client.post(url + "/cover-candidates/host-import",
                       data={k: req[k] for k in ("request_id", "expected_plan_revision", "expected_cover_candidate_count")},
                       files={"image_file": ("host.png", _png_bytes(480, 360), "image/png")})


def test_api_drops_late_image_even_if_host_changes_scene_back(tmp_path, monkeypatch):
    provider = MockImageProvider()
    with TestClient(create_app(str(tmp_path / "api.db"), image_provider=provider)) as client:
        task, plan, revision = _prepare(client)
        original_generate = provider.generate
        def slow_generate(**kwargs):
            assert SCENE in kwargs["prompt"] and ORIGINAL not in kwargs["prompt"]
            _revise(client, plan, _revise(client, plan, revision, OTHER), CONCEPT)
            return original_generate(**kwargs)
        monkeypatch.setattr(provider, "generate", slow_generate)
        res = client.post(plan + "/cover-candidates/generate", json={"expected_task_version": client.get(task).json()["task"]["version"]})
        assert res.status_code == 409, res.text
        w = client.get(plan + "/cover-candidates").json()
        assert not w["candidates"] and w["selected_cover"] is None


def test_host_rechecks_concept_after_ocr_and_preserves_previous_candidates(tmp_path, monkeypatch):
    from visual_director import main
    db = str(tmp_path / "host.db")
    with (TestClient(create_app(db, image_provider=MockImageProvider())) as client,
          TestClient(create_app(db, image_provider=MockImageProvider())) as other_session):
        _, plan, revision = _prepare(client)
        def request():
            req, = client.get(plan + "/host-image-context", params={"asset_type": "cover"}).json()["requests"]
            return req
        first = request()
        assert SCENE in first["prompt"] and ORIGINAL not in first["prompt"]
        imported = _import(client, plan, first)
        assert imported.status_code == 200, imported.text
        w = imported.json()["workspace"]
        assert w["candidates"][0]["cover_concept_status"] == "current" and w["selected_cover"] is None
        late = request()
        real_ocr = main.verify_no_text
        def slow_ocr(data):
            _revise(other_session, plan, revision, OTHER)
            return real_ocr(data)
        monkeypatch.setattr(main, "verify_no_text", slow_ocr)
        assert _import(client, plan, late).status_code == 409
        w = client.get(plan + "/cover-candidates").json()
        old, = w["candidates"]
        assert old["cover_concept_status"] == "previous" and w["selected_cover"] is None
        assert OTHER["scene"] in request()["prompt"]


def _edit(client, task, content, *, title=False, block_id="block-002"):
    revision = client.get(task + "/content-editor").json()["revision"]
    target = {"target": "title"} if title else {"target": "block", "block_id": block_id}
    res = client.patch(task + "/content-editor", json={**target, "expected_revision": revision, "content": content})
    assert res.status_code == 200, res.text


def _generate(client, task, plan):
    return client.post(plan + "/cover-candidates/generate",
                       json={"expected_task_version": client.get(task).json()["task"]["version"]})


@pytest.mark.parametrize("profile", ["generic", "seedream"])
def test_source_edit_blocks_host_but_workbench_can_generate_from_current_title_and_theme(tmp_path, monkeypatch, profile):
    provider = MockImageProvider()
    if profile == "seedream":
        monkeypatch.setattr(provider, "model", "seedream-test")
    sent = []
    real_generate = provider.generate
    def record(**kwargs):
        sent.append(kwargs["prompt"])
        return real_generate(**kwargs)
    monkeypatch.setattr(provider, "generate", record)
    with TestClient(create_app(str(tmp_path / "edits.db"), image_provider=provider)) as client:
        task, plan, revision = _prepare(client, add_slot=True)
        first, = client.get(plan + "/host-image-context", params={"asset_type": "cover"}).json()["requests"]
        saved = _import(client, plan, first)
        assert saved.status_code == 200, saved.text
        cid = saved.json()["candidate"]["id"]
        adopted = client.post(f"{plan}/cover-candidates/{cid}/select",
                              json={"expected_task_version": client.get(task).json()["task"]["version"]})
        assert adopted.status_code == 200, adopted.text
        selection = adopted.json()["workspace"]["selected_cover"]
        # A distinct official theme, a distinct title, and a real body slot expose accidental fallbacks.
        theme = "toy_storybook" if client.get(plan).json()["plan"]["visual_system"] != "toy_storybook" else "youth_campus"
        switch = client.patch(plan + "/theme", json={"visual_system": theme, "expected_plan_revision": revision})
        assert switch.status_code == 200, switch.text
        old, = client.get(plan + "/host-image-context", params={"asset_type": "cover"}).json()["requests"]
        current_title = "雨后的晒纸架"
        _edit(client, task, current_title, title=True)
        _edit(client, task, EDITED)
        host = client.get(plan + "/host-image-context", params={"asset_type": "cover"}).json()
        assert not host["requests"] and host["blocked_targets"][0]["reason"] == "cover_source_changed"
        assert "更新构思" in host["blocked_targets"][0]["message"]
        late = _import(client, plan, old)
        assert late.status_code == 409 and late.json()["error"]["code"] == "host_cover_semantic_context_changed"
        before = client.get(plan + "/cover-candidates").json()
        assert sent == [] and before["selected_cover"] == selection and len(before["candidates"]) == 1
        assert before["cover_source_status"] == "source_changed"

        result = _generate(client, task, plan)
        assert result.status_code == 200, result.text
        prompt, = sent
        assert current_title in prompt
        for stale in (TITLE, SCENE, ORIGINAL, SLOT_SCENE, NARRATIVE, READER_TASK, EDITED):
            assert stale not in prompt
        # Compare against the style actually in use before the source became stale.
        reference = build_cover_prompt(build_cover_brief(
            {"title": current_title, "article_type": "viewpoint_trend"}, client.get(plan).json()["plan"],
            reuse_sources=[]), prompt_profile=profile, candidate_index=2)
        section, end = ("Visual style: ", "STRICT IMAGE-ONLY RULE") if profile == "generic" else ("表面语言为", "只保留")
        assert reference.split(section, 1)[1].split(end, 1)[0] in prompt
        assert ("no text" if profile == "generic" else "不出现文字") in prompt
        ws = result.json()["workspace"]
        prior, fallback = ws["candidates"]
        assert prior["id"] == cid and prior["selected"] and prior["cover_concept_status"] == "source_changed"
        assert not fallback["selected"] and ws["selected_cover"] == selection
        assert ws["cover_source_status"] == "source_changed" and "cover_concept_status" not in fallback
        assert fallback["provider_prompt"] == prompt
        checks = fallback["machine_checks"]
        assert checks["cover_generation_basis"] == "title_theme_fallback" and checks["generated_visual_system"] == theme
        assert checks["generated_title_sha256"] == hashlib.sha256(current_title.encode()).hexdigest()
        assert "cover_concept_sha256" not in checks and "cover_concept_revision" not in checks
        assert client.get(plan).json()["plan"]["cover_concept"] == CONCEPT
        assert not client.get(plan + "/host-image-context", params={"asset_type": "cover"}).json()["requests"]
        _edit(client, task, ORIGINAL)
        restored = client.get(plan + "/cover-candidates").json()
        assert restored["cover_source_status"] == restored["candidates"][0]["cover_concept_status"] == "current"
        assert "cover_concept_status" not in restored["candidates"][1] and restored["selected_cover"] == selection
        assert sent == [prompt]


@pytest.mark.parametrize("during_generation", [
    "title", "title_back", "evidence_restored", "evidence_restored_then_removed", "concept_repaired", "theme",
    "unrelated_paragraph",
])
def test_inflight_title_theme_fallback_distinguishes_relevant_edits(tmp_path, monkeypatch, during_generation):
    provider = MockImageProvider()
    db = str(tmp_path / "race.db")
    with (TestClient(create_app(db, image_provider=provider)) as client,
          TestClient(create_app(db, image_provider=MockImageProvider())) as other):
        task, plan, revision = _prepare(client)
        _edit(client, task, EDITED)
        real_generate = provider.generate
        calls = []
        def slow_generate(**kwargs):
            calls.append(kwargs["prompt"])
            if during_generation.startswith("title"):
                _edit(other, task, "换了一个标题", title=True)
                if during_generation == "title_back":
                    _edit(other, task, TITLE, title=True)
            elif during_generation.startswith("evidence_restored"):
                _edit(other, task, ORIGINAL)
                if during_generation == "evidence_restored_then_removed":
                    _edit(other, task, EDITED)
            elif during_generation == "theme":
                theme = "toy_storybook" if other.get(plan).json()["plan"]["visual_system"] != "toy_storybook" else "youth_campus"
                switch = other.patch(plan + "/theme", json={"visual_system": theme, "expected_plan_revision": revision})
                assert switch.status_code == 200, switch.text
            elif during_generation == "unrelated_paragraph":
                _edit(other, task, "记录完毕，把画架留在阳台。", block_id="block-004")
            else:
                _revise(other, plan, revision, {**OTHER, "source_refs": [{"block_id": "block-002", "quote": EDITED}]})
            return real_generate(**kwargs)
        monkeypatch.setattr(provider, "generate", slow_generate)
        result = _generate(client, task, plan)
        assert len(calls) == 1 and TITLE in calls[0] and SCENE not in calls[0]
        ws = other.get(plan + "/cover-candidates").json()
        assert ws["selected_cover"] is None
        if during_generation == "unrelated_paragraph":
            assert result.status_code == 200, result.text
            candidate, = ws["candidates"]
            assert candidate["machine_checks"]["cover_generation_basis"] == "title_theme_fallback"
        else:
            assert result.status_code == 409 and result.json()["error"]["code"] == "version_conflict"
            assert not ws["candidates"]


@pytest.mark.parametrize("with_concept", [True, False])
def test_valid_concept_and_legacy_slot_still_use_their_original_prompt(tmp_path, with_concept):
    with TestClient(create_app(str(tmp_path / "valid.db"), image_provider=MockImageProvider())) as client:
        task, plan, _ = _prepare(client, add_slot=True, with_concept=with_concept)
        host, = client.get(plan + "/host-image-context", params={"asset_type": "cover"}).json()["requests"]
        result = _generate(client, task, plan)
        assert result.status_code == 200, result.text
        candidate, = result.json()["workspace"]["candidates"]
        assert candidate["provider_prompt"] == host["prompt"]
        assert (SCENE if with_concept else SLOT_SCENE) in host["prompt"]
        assert candidate["machine_checks"].get("cover_generation_basis") != "title_theme_fallback"
        assert candidate.get("cover_concept_status") == ("current" if with_concept else None)
