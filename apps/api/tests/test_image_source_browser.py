"""Check per-image review actions and the source binding after an edit."""

import httpx
import pytest

from test_agent_image_authority import authored_brief
from test_api_workflow import _png_bytes
from test_image_source_binding import article, returned
from test_inline_blur_browser import blur_task, live_page  # noqa: F401 - isolated Workbench
from test_inline_integrity_browser import blur
from visual_director.image_provider import MockImageProvider


CHAIR = "窗边摆着一把木椅。"
RAIN = "窗外下起了大雨。"
SCENE = "午后阳光穿过窗棂，落在一把木椅的椅背上。"


@pytest.fixture
def scene(blur_task, live_page):
    page, pw = live_page
    base = blur_task[0]
    source = f"# 窗边\n\n{CHAIR}\n\n这是另一段。"
    api = base + "/api/v1/article-tasks"
    task = page.request.post(api, multipart={
        "markdown_file": {"name": "window.md", "mimeType": "text/markdown", "buffer": source.encode()},
    }).json()["task"]
    url = f'{api}/{task["id"]}'
    context = page.request.get(url + "/editorial-brief/context").json()["context"]
    brief = authored_brief([{
        "anchor_block_id": "block-002", "source_block_ids": ["block-002"], "purpose": "atmosphere",
        "necessity": "optional", "aspect_ratio": "4:3", "visual_metaphor": SCENE,
        "forbidden_elements": ["text_in_model_image", "qr_code", "logo"],
    }])
    brief["source_binding"] = context["source_binding"]
    brief["article"]["article_type"] = context["planner_input"]["requested_article_type"]
    result = page.request.post(url + "/generate-plans", data={
        "mode": "start", "planner": "host_agent", "expected_task_version": task["version"], "editorial_brief": brief,
    })
    assert result.ok, result.text()
    plan_id = page.request.get(url + "/plans").json()["selected_plan_id"]
    slots = f"{url}/plans/{plan_id}/image-slots"
    requests = []
    page.on("request", lambda r: requests.append(r.post_data_json)
            if r.method == "POST" and r.url.startswith(slots + "/") and r.url.endswith("/generate") else None)
    page.goto(base + result.json()["review_path"], wait_until="networkidle")
    page.get_by_role("tab", name="内容校对", exact=True).click()
    return page, pw, slots, requests


def edit(page, block_id, value):
    frame = page.frame_locator("iframe.preview-frame")
    frame.locator(f'[data-workbench-inline-block-id="{block_id}"]').fill(value)
    blur(page)


def expect_candidate_action(pw, button):
    pw.expect(button).to_be_visible()
    height, font_size = button.evaluate(
        "el => [el.getBoundingClientRect().height, parseFloat(getComputedStyle(el).fontSize)]"
    )
    assert height >= 44 and font_size >= 12, (button.inner_text(), height, font_size)


def test_agent_candidates_without_api_share_one_entry_and_escape_keeps_review_pending(blur_task, live_page):
    page, pw = live_page
    base = blur_task[0]
    with httpx.Client(base_url=base, trust_env=False) as agent:
        task, plan = article(agent, steps=True)
        _, scene_request = agent.get(plan + "/host-image-context").json()["requests"]
        returned(agent, plan, scene_request).raise_for_status()
        review_path = agent.get(task).json()["review_path"]
    page.goto(base + review_path, wait_until="networkidle")
    page.get_by_role("tab", name="配图审核").click()
    pw.expect(page.get_by_role("button", name="让 Agent 配图", exact=True)).to_have_count(1)
    pw.expect(page.locator(".image-generate-button")).to_have_count(0)
    pw.expect(page.locator(".image-upload-button input")).to_have_count(2)
    pw.expect(page.get_by_role("button", name="跳过此处", exact=True)).to_have_count(2)

    review = page.get_by_role("button", name="放大并审核", exact=True)
    expect_candidate_action(pw, review)
    review.click()
    dialog = page.get_by_role("dialog", name="图片大图审核")
    dialog.get_by_role("button", name="采用此图", exact=True).focus()
    page.keyboard.press("Escape")
    pw.expect(dialog).to_be_hidden()
    pw.expect(review).to_be_focused()
    _, slot = page.request.get(base + plan + "/image-slots").json()["items"]
    assert slot["state"]["decision"] == "pending" and not slot["state"]["selected_candidate_id"]


class TestImageApi:
    @pytest.fixture(autouse=True)
    def local_images(self, monkeypatch):
        # Enable the Workbench's API controls but render only local test pixels.
        class LocalProvider(MockImageProvider):
            provider = "images_api"

        monkeypatch.setattr("test_inline_blur_browser.ManualImageProvider", LocalProvider)

    def test_open_panel_refreshes_only_for_the_saved_source_and_waits_for_explicit_reuse(self, scene):
        page, pw, slots, requests = scene
        page.get_by_role("tab", name="配图审核").click()
        normal = page.get_by_role("button", name="生成图片", exact=True)
        pw.expect(normal).to_be_enabled()
        edit(page, "block-003", "只改另一段。")
        current, = page.request.get(slots).json()["items"]
        assert current["source_status"] == "current"
        pw.expect(normal).to_be_enabled()
        edit(page, "block-002", RAIN)
        reuse = page.get_by_role("button", name="按原构思生成")
        pw.expect(reuse).to_be_enabled()
        pw.expect(normal).to_have_count(0)
        pw.expect(page.get_by_role("status").filter(has_text=SCENE)).to_be_visible()
        slot, = page.request.get(slots).json()["items"]
        assert slot["source_status"] == "source_changed"
        assert not requests
        with page.expect_response(f'{slots}/{slot["image_slot_id"]}/generate') as generated:
            reuse.click()
        assert generated.value.ok, generated.value.text()
        request, = requests
        assert request["reuse_scene_for_source"] == slot["current_source_fingerprint"]
        state = generated.value.json()["image_slot"]
        candidate, = state["candidates"]
        assert candidate["machine_checks"]["source_fingerprint"] == slot["current_source_fingerprint"]
        assert not state["selected_candidate_id"]

    def test_opening_after_save_and_restoring_the_source_needs_no_override(self, scene):
        page, pw, slots, requests = scene
        edit(page, "block-002", RAIN)
        page.get_by_role("tab", name="配图审核").click()
        reuse = page.get_by_role("button", name="按原构思生成")
        pw.expect(reuse).to_be_enabled()
        edit(page, "block-002", CHAIR)
        normal = page.get_by_role("button", name="生成图片", exact=True)
        pw.expect(normal).to_be_enabled()
        pw.expect(reuse).to_have_count(0)
        pw.expect(page.get_by_role("status").filter(has_text=SCENE)).to_have_count(0)
        assert not requests
        with page.expect_response(slots + "/*/generate") as generated:
            normal.click()
        assert generated.value.ok, generated.value.text()
        request, = requests
        assert "reuse_scene_for_source" not in request


def test_changed_source_without_image_api_still_allows_skip_and_upload(scene):
    page, pw, slots, requests = scene
    edit(page, "block-002", RAIN)
    page.get_by_role("tab", name="配图审核").click()
    pw.expect(page.get_by_role("status").filter(has_text=SCENE)).to_be_visible()
    pw.expect(page.get_by_role("button", name="工作台生图未配置")).to_have_count(0)
    pw.expect(page.get_by_role("button", name="让 Agent 配图", exact=True)).to_be_enabled()
    with page.expect_response(slots + "/*/skip") as skipped:
        page.get_by_role("button", name="跳过此处").click()
    assert skipped.value.ok, skipped.value.text()
    pw.expect(page.get_by_role("button", name="已跳过")).to_be_visible()
    with page.expect_response(slots + "/*/replace") as uploaded:
        page.locator(".image-upload-button input").set_input_files(
            {"name": "rain.png", "mimeType": "image/png", "buffer": _png_bytes()}
        )
    assert uploaded.value.ok, uploaded.value.text()
    slot, = page.request.get(slots).json()["items"]
    assert slot["source_status"] == "source_changed"
    assert slot["state"]["selected_candidate_id"]
    assert not requests
