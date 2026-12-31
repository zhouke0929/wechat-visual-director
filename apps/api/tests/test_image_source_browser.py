"""Check per-image review actions and the source binding after an edit."""

import base64

import httpx
import pytest

from test_agent_image_authority import authored_brief
from test_api_workflow import _png_bytes
from test_delivery_guard_browser import _copy, _freeze
from test_embedded_clipboard import motion_bytes
from test_image_source_binding import article, returned
from test_inline_blur_browser import blur_task, live_page  # noqa: F401 - isolated Workbench
from test_inline_integrity_browser import blur
from visual_director.image_provider import MockImageProvider
from visual_director.wechat_publisher import WechatDraftPublisher


CHAIR = "窗边摆着一把木椅。"
RAIN = "窗外下起了大雨。"
SCENE = "午后阳光穿过窗棂，落在一把木椅的椅背上。"


def _plan(page, base, source, intents):
    api = base + "/api/v1/article-tasks"
    task = page.request.post(api, multipart={
        "markdown_file": {"name": "window.md", "mimeType": "text/markdown", "buffer": source.encode()},
    }).json()["task"]
    url = f'{api}/{task["id"]}'
    context = page.request.get(url + "/editorial-brief/context").json()["context"]
    brief = authored_brief(intents)
    brief["source_binding"] = context["source_binding"]
    brief["article"]["article_type"] = context["planner_input"]["requested_article_type"]
    result = page.request.post(url + "/generate-plans", data={
        "mode": "start", "planner": "host_agent", "expected_task_version": task["version"], "editorial_brief": brief,
    })
    assert result.ok, result.text()
    return url, base + result.json()["review_path"]


@pytest.fixture
def scene(blur_task, live_page):
    page, pw = live_page
    url, review = _plan(page, blur_task[0], f"# 窗边\n\n{CHAIR}\n\n这是另一段。", [{
        "anchor_block_id": "block-002", "source_block_ids": ["block-002"], "purpose": "atmosphere",
        "necessity": "optional", "aspect_ratio": "4:3", "visual_metaphor": SCENE,
        "forbidden_elements": ["text_in_model_image", "qr_code", "logo"],
    }])
    plan_id = page.request.get(url + "/plans").json()["selected_plan_id"]
    slots = f"{url}/plans/{plan_id}/image-slots"
    requests = []
    page.on("request", lambda r: requests.append(r.post_data_json)
            if r.method == "POST" and r.url.startswith(slots + "/") and r.url.endswith("/generate") else None)
    page.goto(review, wait_until="networkidle")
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


@pytest.mark.parametrize("fmt", ["png", "gif"])
def test_changed_source_without_image_api_still_allows_skip_and_upload(scene, fmt):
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
    control = page.locator(".image-upload-button input")
    assert f"image/{fmt}" in control.get_attribute("accept").split(",")
    data = _png_bytes() if fmt == "png" else motion_bytes("GIF", ["red", "blue"])
    with page.expect_response(slots + "/*/replace") as uploaded:
        control.set_input_files({"name": f"rain.{fmt}", "mimeType": f"image/{fmt}", "buffer": data})
    assert uploaded.value.ok, uploaded.value.text()
    slot, = page.request.get(slots).json()["items"]
    assert slot["source_status"] == "source_changed"
    assert slot["state"]["selected_candidate_id"]
    assert not requests


def _check_widths(page, control):
    desktop = page.viewport_size
    for width in (375, desktop["width"]):
        page.set_viewport_size({**desktop, "width": width})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert control.evaluate("el => el.clientWidth > 0 && el.scrollWidth <= el.clientWidth")


@pytest.mark.parametrize("fmt", ["gif", "webp"])
def test_original_motion_without_planned_slots_and_local_copy(blur_task, live_page, fmt, monkeypatch):
    page, pw = live_page
    url, review = _plan(page, blur_task[0], f"# 窗边\n\n{CHAIR}\n\n![清晨](./morning.{fmt})", [])
    page.goto(review, wait_until="networkidle")
    tab = page.get_by_role("tab", name="配图审核")
    pw.expect(tab).to_contain_text("1 张原图待导入")
    tab.click()
    _check_widths(page, page.get_by_role("region", name="待导入的原稿图片"))
    original = page.get_by_role("region", name="待导入的原稿图片").locator("input")
    assert f"image/{fmt}" in original.get_attribute("accept").split(",")
    data = motion_bytes(fmt.upper(), ["green", "blue"])
    with page.expect_response("**/source_image_requires_import/replace-asset") as uploaded:
        original.set_input_files({"name": f"morning.{fmt}", "mimeType": f"image/{fmt}", "buffer": data})
    assert uploaded.value.ok, uploaded.value.text()
    pw.expect(tab.locator("small")).to_have_text("1 张原图")
    # _copy exercises the real ClipboardItem; it never changes the OS clipboard.
    copied = _copy(page, url)
    assert copied.ok, copied.text()
    toast = page.locator(".toast-success")
    pw.expect(toast).to_contain_text("图文已复制")
    assert f"data:image/{fmt};base64," + base64.b64encode(data).decode() in page.evaluate("window.copied")
    if fmt == "webp":
        pw.expect(toast).to_contain_text("原图 1 是动画 WebP")
    else:
        pw.expect(toast).not_to_contain_text("动画 WebP")
    page.get_by_role("tab", name="文章封面").click()
    if fmt == "gif":
        reuse = page.get_by_role("button", name="原稿图片 1 取首帧")
        pw.expect(reuse).to_be_visible()
        _check_widths(page, reuse)
    cover = page.get_by_label("上传并采用")
    assert "image/gif" not in cover.get_attribute("accept").split(",")
    with page.expect_response("**/missing_cover/replace-asset") as replaced:
        cover.set_input_files({"name": "cover.png", "mimeType": "image/png", "buffer": _png_bytes(900, 383)})
    assert replaced.value.ok, replaced.value.text()
    frozen = _freeze(page, url)
    assert frozen.ok, frozen.text()
    if fmt == "webp":
        _check_webp_locations(page, pw, monkeypatch)
    else:
        assert frozen.json()["revision"]["asset_summary"]["body_gif_count"] == 1
        _check_gif_fallback(page, pw)


def _check_webp_locations(page, pw, monkeypatch):
    # Use the real frozen copy and both real validation paths. Only the local
    # clipboard size failure is simulated, to expose the fallback button.
    monkeypatch.setattr(WechatDraftPublisher, "_credentials", lambda self: ("test", "test", "test"))
    monkeypatch.setattr(WechatDraftPublisher, "_access_token", lambda *a, **kw: pytest.fail("Unexpected upload"))
    page.reload(wait_until="networkidle")
    page.evaluate("() => Object.defineProperty(navigator.clipboard, 'write', {value:async () => {}})")
    copy = page.get_by_role("button", name="复制图文", exact=True)
    copy.click()
    pw.expect(page.locator(".toast-success")).to_contain_text("原图 1 是动画 WebP")
    page.route("**/clipboard", _too_large)
    copy.click()
    page.get_by_role("button", name="上传图片后复制").click()
    error = page.get_by_role("alert")
    pw.expect(error).to_contain_text("原图 1 是动画 WebP")
    _check_widths(page, error)
    with page.expect_response("**/wechat-draft") as response:
        page.get_by_role("button", name="保存到微信公众号草稿箱").click()
    assert response.value.json()["operation"]["last_error"]["code"] == "animated_webp_requires_gif"
    pw.expect(error).to_contain_text("原图 1 是动画 WebP")
    pw.expect(page.locator(".toast-success")).to_have_count(0)


def _check_gif_fallback(page, pw):
    # Simulate configured WeChat and a local size limit, never make an external request.
    uploads = []

    def simulate_upload(route):
        uploads.append(route.request.method)
        route.fulfill(json={"html": "<p>模拟图文</p>", "text": "模拟图文", "warnings": []})

    page.route("**/publishers/wechat/status", lambda route: route.fulfill(json={"ready": True}))
    page.route("**/clipboard/wechat", simulate_upload)
    page.route("**/clipboard", _too_large)
    page.reload(wait_until="networkidle")
    page.evaluate("() => Object.defineProperty(navigator.clipboard, 'write', {value:async () => {}})")
    page.get_by_role("button", name="复制图文", exact=True).click()
    fallback = page.get_by_role("region", name="复制备用方式")
    pw.expect(fallback).to_contain_text("正文 GIF 会保存到微信公众号素材库")
    upload = fallback.get_by_role("button", name="上传图片后复制")
    pw.expect(upload).to_be_enabled()
    _check_widths(page, fallback)
    assert not uploads
    upload.click()
    pw.expect(fallback).to_have_count(0)
    pw.expect(page.locator(".toast-success")).to_contain_text("图文已复制")
    assert uploads == ["POST"]


def _too_large(route):
    route.fulfill(status=409, json={"error": {"code": "clipboard_too_large", "message": "图文过大"}})


@pytest.mark.parametrize("ready", [False, True])
def test_oversize_working_copy_offers_only_available_exit(blur_task, live_page, ready):
    page, pw = live_page
    url = blur_task[0] + blur_task[1]
    if ready:
        page.route("**/publishers/wechat/status", lambda route: route.fulfill(json={"ready": True}))
        page.reload(wait_until="networkidle")
    page.route(url + "/clipboard?*", _too_large)
    assert _copy(page, url).status == 409
    pw.expect(page.locator(".toast-error")).to_contain_text("创建公众号草稿" if ready else "下载交付包")
    assert not page.evaluate("Boolean(window.copied)")
