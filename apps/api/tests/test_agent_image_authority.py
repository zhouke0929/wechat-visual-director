"""Host planning through the two actual image prompt compilers, without any provider calls."""
import copy
import json
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from visual_director.brief_compiler import compile_editorial_brief_recommended
from visual_director.brief_errors import BriefDecisionError
from visual_director.image_intent import build_visual_intent, resolve_display_copy
from visual_director.image_provider import MockImageProvider, build_provider_prompt
from visual_director.infographic_overlay import resolve_overlay_copy
from visual_director.main import create_app
from visual_director.parser import parse_markdown
from visual_director.text_planner import TextPlannerRequest, adopt_host_agent_editorial_brief


CHAIR_MD = "# 修木椅\n\n- 木胶\n- 棉布\n\n来修椅腿。\n\n1. 涂胶\n2. 夹紧"
CHAIR = parse_markdown(CHAIR_MD)
IMAGE = {
    "anchor_block_id": "block-004", "source_block_ids": ["block-002", "block-004"],
    "purpose": "structured_infographic", "necessity": "recommended", "aspect_ratio": "16:9",
    "visual_metaphor": "工作台上两只手正在修同一把矮木椅", "layout_family": "pathway",
    "display_labels": ["涂胶", "夹紧"], "forbidden_elements": ["qr_code", "logo", "text_in_model_image"],
}


def authored_brief(images):
    return {
        "schema_version": "editorial_brief.v0.1", "facts_locked": True,
        "article": {"article_type": "tutorial_steps", "reader_task": "理解这篇稿的原文", "narrative": "按原稿顺序阅读。",
                    "audience": ["读者"]}, "sections": [], "image_intents": images,
        "art_direction": {"tone": ["清晰"], "palette_roles": ["deep_navy", "warm_ivory"],
                          "style_family": "editorial_paper_cut", "avoid_recent_patterns": []},
    }


def slots(article, images):
    request = TextPlannerRequest(parsed=article, article_type="tutorial_steps", history_window=5,
                                 recent_summaries=[], brand_config={})
    accepted = adopt_host_agent_editorial_brief(authored_brief(images), request)
    return compile_editorial_brief_recommended(article, accepted.brief, 5, [])["image_slots"]


@pytest.mark.parametrize("profile", ["generic", "seedream"])
def test_two_step_labels_select_the_right_list_keep_direction_metaphor_and_ratio(profile):
    assert slots(CHAIR, []) == []
    image, = slots(CHAIR, [IMAGE])
    assert image["fact_bindings"]["item_refs"] == ["block-004:item:0", "block-004:item:1"]
    intent = image["visual_intent"]
    assert (intent["visual_role"], intent["layout_family"]) == ("explain_sequence", "pathway")
    title, items = resolve_overlay_copy(CHAIR, image["fact_bindings"], intent_version=intent["intent_version"])
    assert title == "原文图解" and items == ["涂胶", "夹紧"]
    prompt = build_provider_prompt(image, "tutorial_steps", infographic_title=title, infographic_items=items, prompt_profile=profile)
    assert "横版16:9" in prompt and "4:3" not in prompt and IMAGE["visual_metaphor"] in prompt
    assert '1.“涂胶”' in prompt and '2.“夹紧”' in prompt and "木胶" not in prompt


@pytest.mark.parametrize("changes,field", [
    ({"display_labels": []}, "source_block_ids"),
    ({"source_block_ids": ["block-002"]}, "source_block_ids"),
    ({"anchor_block_id": "block-999"}, "anchor_block_id"),
    ({"source_block_ids": ["block-003"], "anchor_block_id": "block-003"}, "source_block_ids"),
    ({"display_labels": ["涂胶", "不存在"]}, "display_labels"),
    ({"visual_role": "compare_options"}, "layout_family"),
    ({"layout_family": None}, "visual_role"),
])
def test_ambiguous_or_impossible_choices_are_returned_to_the_agent(changes, field):
    draft = {**copy.deepcopy(IMAGE), **changes}
    unchanged = copy.deepcopy(draft)
    with pytest.raises(BriefDecisionError) as error:
        slots(CHAIR, [draft])
    assert error.value.path == f"image_intents[0].{field}"
    assert draft == unchanged


@pytest.mark.parametrize("profile", ["generic", "seedream"])
def test_unsigned_labels_keep_all_conditions_and_negation(profile):
    source = parse_markdown("# 换教室\n\n- 不要看招生章程，临时教室只在系统里同步。\n- 先核实变更通知，只有周三的课换教室。")
    image, = slots(source, [{**IMAGE, "anchor_block_id": "block-002", "source_block_ids": ["block-002"],
                             "display_labels": [], "layout_family": "binary_comparison"}])
    title, items = resolve_overlay_copy(source, image["fact_bindings"], intent_version=image["visual_intent"]["intent_version"])
    prompt = build_provider_prompt(image, infographic_title=title, infographic_items=items, prompt_profile=profile)
    assert all(f'“{item}”' in prompt for item in items)
    assert '“招生章程”' not in prompt and "关键步骤" not in prompt


def test_new_infographics_do_not_strip_decimals_as_list_markers():
    parsed = parse_markdown("# 耐力\n\n## 2.5小时和1.5小时\n\n- 2.5小时，不超时\n- 1.5小时，上限不变")
    image, = slots(parsed, [{**IMAGE, "anchor_block_id": "block-003", "source_block_ids": ["block-002", "block-003"],
                             "display_labels": [], "layout_family": "binary_comparison"}])
    intent = image["visual_intent"]
    title, items = resolve_overlay_copy(parsed, image["fact_bindings"], intent_version=intent["intent_version"])
    assert resolve_display_copy(intent, title, items) == ("2.5小时和1.5小时", ["2.5小时，不超时", "1.5小时，上限不变"])


def test_edited_node_count_does_not_redraw_retarget_or_block_unillustrated_delivery(tmp_path):
    with TestClient(create_app(str(tmp_path / "rebind.db"), image_provider=MockImageProvider())) as client:
        created = client.post("/api/v1/article-tasks", files={"markdown_file": ("chair.md", CHAIR_MD.encode(), "text/markdown")})
        task = created.json()["task"]
        url = f'/api/v1/article-tasks/{task["id"]}'
        brief = authored_brief([IMAGE])
        context = client.get(f"{url}/editorial-brief/context").json()["context"]
        brief["article"]["article_type"] = context["planner_input"]["requested_article_type"]
        brief["source_binding"] = context["source_binding"]
        started = client.post(f"{url}/generate-plans", json={"mode": "start", "expected_task_version": task["version"],
                             "planner": "host_agent", "host_model": "integration-fixture", "editorial_brief": brief})
        assert started.status_code == 202, started.text
        plan = client.get(f"{url}/plans").json()["plans"][0]
        plan_url = f'{url}/plans/{plan["id"]}'
        slot_url = f'{plan_url}/image-slots/{plan["image_slots"][0]["image_slot_id"]}'

        def state():
            return client.get(f"{plan_url}/image-slots").json()["items"][0]["state"]

        def edit(rows):
            revision = client.get(f"{url}/content-editor").json()["revision"]
            changed = client.patch(f"{url}/content-editor", json={"expected_revision": revision, "target": "block",
                               "block_id": "block-004", "content": rows})
            assert changed.status_code == 200, changed.text

        def check_images():
            return client.get(f"{url}/publication-readiness").json()["checks"]["image_slots_decided"]

        def clipboard():
            return client.get(f"{url}/clipboard", headers={"X-Local-Intent": "local-operator"},
                              params={"plan_id": plan["id"], "plan_revision": client.get(f"{url}/plans").json()["plans"][0]["revision"],
                                      "content_revision": client.get(f"{url}/content-editor").json()["revision"]})

        edit(["联系 test@example.org", "夹紧"])
        context = client.get(f"{plan_url}/host-image-context").json()
        assert any(item["reason"] == "provider_prompt_sensitive" for item in context["blocked_targets"])
        assert "test@example.org" not in str(context["requests"])
        edit(["不要涂胶，只有发现榫头拼接松动、反复检查确认结构稳定之后才能重新评估是否使用木胶。", "夹紧"])
        assert check_images() == "pass" and clipboard().status_code == 200
        context = client.get(f"{plan_url}/host-image-context").json()
        assert any(item["reason"] == "infographic_copy_too_long" for item in context["blocked_targets"])
        blocked = client.post(f"{slot_url}/generate", json={"mode": "start", "expected_image_revision": state()["image_revision"]})
        assert blocked.status_code == 422 and not state()["candidates"], blocked.text

        edit(["涂胶"])
        assert check_images() == "pass"
        assert clipboard().status_code == 200 and "image-slot-anchor" not in clipboard().json()["html"]
        context = client.get(f"{plan_url}/host-image-context").json()
        assert any(item["reason"] == "infographic_source_changed" for item in context["blocked_targets"])
        assert not any(item.get("image_slot_id") for item in context["requests"])
        blocked = client.post(f"{slot_url}/generate", json={"mode": "start", "expected_image_revision": state()["image_revision"]})
        assert blocked.status_code == 422, blocked.text
        assert not state()["candidates"]

        edit(["涂胶", "夹紧"])
        issued = client.post(f"{slot_url}/generate", json={"mode": "start", "expected_image_revision": state()["image_revision"]})
        assert issued.status_code == 200, issued.text
        selected = state()["candidates"][0]["id"]
        adopt = client.post(f"{slot_url}/candidates/{selected}/accept", json={"expected_image_revision": state()["image_revision"], "text_verified": True})
        assert adopt.status_code == 200, adopt.text
        edit(["涂胶", "夹紧", "静置"])
        assert state()["selected_candidate_id"] == selected and check_images() == "blocking"
        assert clipboard().status_code == 409

        # A human is allowed to explicitly replace the now-stale illustration.
        data = BytesIO()
        Image.new("RGB", (480, 270)).save(data, format="PNG")
        replace = client.post(f"{slot_url}/replace", data={"expected_image_revision": state()["image_revision"]},
                              files={"image_file": ("revised.png", data.getvalue(), "image/png")})
        assert replace.status_code == 200 and check_images() == "pass", replace.text
        assert clipboard().status_code == 200
        edit(["涂胶", "夹紧", "静置一晚"])
        assert check_images() == "blocking"
        skipped = client.post(f"{slot_url}/skip", json={"expected_image_revision": state()["image_revision"]})
        assert skipped.status_code == 200 and check_images() == "pass"
        assert clipboard().status_code == 200


@pytest.mark.parametrize("version", ["image_visual_intent.v2", "image_visual_intent.v3"])
def test_legacy_slot_only_rebinds_actually_edited_copy_not_its_neighbors(tmp_path, version):
    # These are persisted, historically truncated references. Re-opening the
    # article and unrelated edits must leave the old host-image request intact.
    original = ["招生章程" + "记录相同的课程范围和原始条件。" * 12, "课程结构"]
    md = "# 原稿\n\n无关段落。\n\n## 小节\n\n" + "\n".join("- " + s for s in original)
    with TestClient(create_app(str(tmp_path / "legacy.db"))) as client:
        task = client.post("/api/v1/article-tasks", files={"markdown_file": ("old.md", md.encode(), "text/markdown")}).json()["task"]
        url = f'/api/v1/article-tasks/{task["id"]}'
        brief = authored_brief([{**IMAGE, "source_block_ids": ["block-003", "block-004"], "display_labels": ["招生章程", "课程结构"]}])
        context = client.get(f"{url}/editorial-brief/context").json()["context"]
        brief["article"]["article_type"] = context["planner_input"]["requested_article_type"]
        brief["source_binding"] = context["source_binding"]
        submitted = client.post(f"{url}/generate-plans", json={"mode": "start", "expected_task_version": task["version"],
                                "planner": "host_agent", "editorial_brief": brief})
        assert submitted.status_code == 202, submitted.text
        def plan():
            return client.get(f"{url}/plans").json()["plans"][0]
        repo = client.app.state.repository
        old_plan = repo.get_plan(task["id"], plan()["id"])
        image = old_plan["image_slots"][0]
        old_intent = build_visual_intent(purpose="structured_infographic", subject="原来手绘的方向",
                               article_type="tutorial_steps", fact_anchors=original, legacy_replay=True)
        old_intent["intent_version"] = version
        old_intent["fact_anchors"] = [s[:120] for s in original]
        old_intent["article_art_direction"] = None
        image["visual_intent"] = old_intent
        repo.connection.execute("UPDATE plans SET plan_json=? WHERE id=?", (json.dumps(old_plan), old_plan["id"]))
        repo.connection.commit()

        def edit(block_id, content):
            revision = client.get(f"{url}/content-editor").json()["revision"]
            changed = client.patch(f"{url}/content-editor", json={"expected_revision": revision, "target": "block",
                                   "block_id": block_id, "content": content})
            assert changed.status_code == 200, changed.text
            return plan()["image_slots"][0]["visual_intent"]
        context_url = f'{url}/plans/{old_plan["id"]}/host-image-context'
        request = client.get(context_url).json()["requests"][0]
        assert edit("block-002", "只修改不相关的段落。") == old_intent
        assert client.get(context_url).json()["requests"][0]["prompt_sha256"] == request["prompt_sha256"]
        assert edit("block-003", "更正小节名称")["subject"] == "更正小节名称"
        edited = edit("block-004", [original[0] + "不适用。", original[1]])
        assert edited["visual_grammar"]["display_labels"] == [original[0] + "不适用。", original[1]]
        assert edited["visual_grammar"]["node_visuals"] == ["对应的具象物体", old_intent["visual_grammar"]["node_visuals"][1]]
        assert any(it["reason"] == "infographic_copy_too_long" for it in client.get(context_url).json()["blocked_targets"])
