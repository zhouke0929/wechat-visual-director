"""Local poster handoff only. Never write the OS clipboard or contact WeChat."""

import pytest

from test_api_workflow import _png_bytes
from test_delivery_guard_browser import _copy, _freeze
from test_delivery_labels_browser import _publisher
from test_image_source_browser import _check_widths, _plan, _too_large
from test_inline_blur_browser import blur_task, live_page  # noqa: F401 - isolated workbench


@pytest.fixture
def posters(blur_task, live_page):
    page, pw = live_page
    # The fixture opens an ordinary article first.
    note = page.locator(".video-poster-note")
    pw.expect(note).to_have_count(0)
    url, review = _plan(page, blur_task[0], """# 看两次现场

先看现场。

![舞台全景](stage.jpg)

[![街角乐队的第一场演奏](one.jpg)](private/a.mp4)

再听返场。

[![](two.jpg)](private/b.mp4)
""", [])
    page.goto(review, wait_until="networkidle")
    summary = note.locator("summary")
    pw.expect(summary).to_contain_text("2 处视频")
    pw.expect(note.locator("li").first).to_be_hidden()
    summary.press("Enter")
    pw.expect(note.get_by_text("待导入")).to_have_count(2)
    page.get_by_role("tab", name="配图审核").click()
    originals = page.get_by_role("region", name="待导入的原稿图片").locator("input")
    for i in range(3):
        with page.expect_response("**/source_image_requires_import/replace-asset") as uploaded:
            originals.first.set_input_files({
                "name": f"{i}.png", "mimeType": "image/png", "buffer": _png_bytes(color=(50, 100 + i * 70, 150)),
            })
        assert uploaded.value.ok, uploaded.value.text()
        pw.expect(note.locator("img")).to_have_count(i)
    pw.expect(note.locator("li")).to_contain_text(["原图 2", "原图 3"])
    pw.expect(note.locator("li")).to_contain_text(["街角乐队的第一场演奏", "视频海报"])
    pw.expect(note).not_to_contain_text("private")
    _check_widths(page, note)
    summary.press("Space")
    page.get_by_role("tab", name="文章封面").click()
    with page.expect_response("**/missing_cover/replace-asset") as cover:
        page.get_by_label("上传并采用").set_input_files({
            "name": "cover.png", "mimeType": "image/png", "buffer": _png_bytes(900, 383),
        })
    assert cover.value.ok, cover.value.text()
    page.reload(wait_until="networkidle")
    pw.expect(summary).to_contain_text("2 处视频")
    return page, pw, url


def test_poster_handoff_survives_copy_freeze_reload_and_explicit_fallback(posters):
    page, pw, url = posters
    copied = _copy(page, url)
    assert copied.ok, copied.text()
    toast = page.locator(".toast-success")
    pw.expect(toast).to_contain_text("2 处视频")
    body = page.evaluate("window.copied")
    assert all(s not in body for s in ["private/", ".mp4", "公众号后台"])
    frozen = _freeze(page, url)
    assert frozen.ok, frozen.text()
    page.locator(".publication-proof-sheet").wait_for()
    page.route("**/publishers/wechat/status", lambda route: route.fulfill(json={"ready": True}))
    page.reload(wait_until="networkidle")
    note = page.locator(".video-poster-note")
    note.locator("summary").click()
    pw.expect(note.locator("li")).to_contain_text(["原图 2", "原图 3"])
    pw.expect(note.locator("li")).to_contain_text(["街角乐队的第一场演奏", "视频海报"])
    pw.expect(note.locator("img")).to_have_count(2)
    for image in note.locator("img").all():
        assert "/publication-assets/" in image.get_attribute("src")
        image.evaluate("el => el.decode()")
    _check_widths(page, note)
    page.evaluate("() => Object.defineProperty(navigator.clipboard, 'write', {value:async () => {}})")
    copy = page.get_by_role("button", name="复制图文", exact=True)
    copy.click()
    pw.expect(toast).to_contain_text("2 处视频")
    page.route("**/clipboard", _too_large)
    page.route("**/clipboard/wechat", lambda route: route.fulfill(json={
        "html": "<p>测试</p>", "text": "测试", "warnings": ["请检查动图。"], "video_poster_count": 2,
    }))
    copy.click()
    pw.expect(page.get_by_role("alert")).to_contain_text("图文过大")
    pw.expect(toast).to_have_count(0)
    page.get_by_role("button", name="上传图片后复制").click()
    pw.expect(toast).to_contain_text("2 处视频")
    pw.expect(toast).to_contain_text("请检查动图")


def test_freeze_and_create_draft_in_one_click(posters):
    page, pw, url = posters
    attempts = _publisher(page, url, "configured")
    assert _freeze(page, url, "创建公众号草稿").ok
    pw.expect(page.locator(".toast-success")).to_contain_text("2 处视频")
    pw.expect(page.locator(".video-poster-note summary")).to_contain_text("2 处视频")
    # The success notice precedes the frozen iframe's image requests. Check
    # the actual handoff before closing Chromium and cutting off those reads.
    frame = page.frame_locator(".frozen-preview-workspace iframe")
    thumbnails = page.locator(".video-poster-note img")
    pw.expect(thumbnails).to_have_count(2)
    for thumbnail in thumbnails.all():
        path = thumbnail.evaluate("img => new URL(img.src).pathname")
        poster = frame.locator(f'img[src$="{path}"]')
        pw.expect(poster).to_have_count(1)
        poster.evaluate("img => img.decode()")
    page.wait_for_load_state("networkidle")
    assert len(attempts) == 1


@pytest.mark.parametrize("status", ["failed", "unknown"])
def test_frozen_draft_handoff_only_after_success(posters, status):
    page, pw, url = posters
    frozen = _freeze(page, url)
    assert frozen.ok, frozen.text()
    revision_id = frozen.json()["revision"]["id"]
    page.locator(".publication-proof-sheet").wait_for()
    receipts = []

    def record(route):
        receipts[:] = [{"id": "test-draft", "version": 1, "revision_id": revision_id,
                        "provider": "wechat_api", "status": status}]
        route.fulfill(json={"operation": receipts[0]})

    page.route("**/wechat-draft", record)
    page.route("**/wechat-retry", record)
    page.route("**/resolve-unknown", record)
    page.route("**/publishers/wechat/status", lambda route: route.fulfill(json={"ready": True}))
    page.route(url + "/draft-operations", lambda route: route.fulfill(json={"items": receipts}))
    page.reload(wait_until="networkidle")
    page.get_by_role("button", name="保存到微信公众号草稿箱").click()
    pw.expect(page.get_by_role("alert")).to_contain_text("未知" if status == "unknown" else "失败")
    pw.expect(page.locator(".toast-success")).to_have_count(0)
    if status == "unknown":
        pw.expect(page.get_by_role("button", name="修正后重试")).to_have_count(0)
        status = "succeeded"
        page.once("dialog", lambda dialog: dialog.accept())
        page.get_by_role("button", name="后台已找到草稿").click()
        pw.expect(page.locator(".toast-success")).to_contain_text("已记录后台核对结果")
    else:
        status = "succeeded"
        page.get_by_role("button", name="修正后重试").click()
    pw.expect(page.locator(".toast-success")).to_contain_text("2 处视频")
