"""Compare two real themes at the same place in a long, editable proof."""

import httpx
import pytest

from host_fixture import submit_fixture
from test_backup_catalog import isolated_app  # noqa: F401 - used by settings_page
from test_settings_backups_browser import settings_page  # noqa: F401 - isolated app, browser_server and Chromium


@pytest.fixture
def reading_desk(settings_page):
    page, pw, _ = settings_page
    page.set_viewport_size({"width": 1366, "height": 768})
    # Identical sentences in different sections are different reading positions.
    manuscript = "# 沿着河流走过十座桥\n\n清晨，从河东的旧码头出发。\n\n" + "\n\n".join(
        f"## 第{number}座桥\n\n> 桥上看风景，桥下有船过。\n\n"
        "桥头的长椅上坐着几位老人。阳光落在他们的报纸上，远远就能听见谈笑声。\n\n"
        f"我在第{number}座桥边停下，记下河水的颜色。"
        for number in range(1, 11)
    )
    with httpx.Client(base_url=page.url.removesuffix("/settings"), trust_env=False) as client:
        task = client.post("/api/v1/article-tasks", files={
            "markdown_file": ("bridges.md", manuscript.encode(), "text/markdown"),
        }).raise_for_status().json()["task"]
        url = f'/api/v1/article-tasks/{task["id"]}'
        submit_fixture(client, url, task["version"]).raise_for_status()
        plan = client.get(f"{url}/plans").raise_for_status().json()["plans"][0]
        if plan["visual_system"] != "structured_grid":
            client.patch(f'{url}/plans/{plan["id"]}/theme', json={
                "visual_system": "structured_grid", "expected_plan_revision": plan["revision"],
            }).raise_for_status()
    page.goto(f'/tasks/{task["id"]}', wait_until="networkidle")
    pw.expect(page.locator("[data-current-theme]")).to_have_attribute("data-current-theme", "structured_grid")
    return page, pw


def change_theme(page, pw, button, target):
    iframe = page.locator("iframe.preview-frame")
    previous = iframe.get_attribute("src")
    button.click()
    pw.expect(page.locator("[data-current-theme]")).to_have_attribute("data-current-theme", target)
    # A selected card alone doesn't mean the new proof has replaced the old one.
    pw.expect(iframe).not_to_have_attribute("src", previous)
    pw.expect(page.locator(".preview-frame-state")).to_have_count(0)


def test_switch_and_undo_keep_the_reading_paragraph_and_saved_changes(reading_desk):
    page, pw = reading_desk
    page.get_by_role("tab", name="内容校对").click()
    proof = page.frame_locator("iframe.preview-frame")
    paragraph = proof.get_by_role("textbox").filter(has_text="桥头的长椅上").nth(5)
    paragraph.evaluate("el => el.scrollIntoView({block:'center',behavior:'instant'})")
    pw.expect(paragraph).to_be_in_viewport(ratio=0.9)
    block = paragraph.get_attribute("data-workbench-inline-block-id")
    assert block
    anchor = proof.locator(f'[data-workbench-inline-block-id="{block}"]')
    note = proof.get_by_role("textbox").filter(has_text="我在第6座桥边")
    pw.expect(note).to_be_in_viewport(ratio=0.9)
    edited = "我在第6座桥边停下，拍下一艘路过的小船。"
    card = page.locator('button[data-theme="pop_poster"]')
    undo = page.get_by_role("button", name="回到上一版", exact=True)

    note.fill(edited)
    for button, target in ((card, "pop_poster"), (undo, "structured_grid")):
        change_theme(page, pw, button, target)
        # Visibility alone isn't enough: off-screen paragraphs also have a layout box.
        pw.expect(anchor).to_be_in_viewport(ratio=0.9)
        pw.expect(note).to_have_text(edited)

    page.reload(wait_until="networkidle")
    page.get_by_role("tab", name="内容校对").click()
    pw.expect(note).to_have_text(edited)


def test_unsaved_change_blocks_undo_without_losing_the_paragraph(reading_desk):
    page, pw = reading_desk
    change_theme(page, pw, page.locator('button[data-theme="pop_poster"]'), "pop_poster")
    pw.expect(page.get_by_role("tab", name="手机预览")).to_have_attribute("aria-selected", "true")
    page.get_by_role("tab", name="内容校对").click()
    field = page.frame_locator("iframe.preview-frame").get_by_role("textbox").filter(has_text="我在第6座桥边")
    field.evaluate("el => el.scrollIntoView({block:'center',behavior:'instant'})")
    undo = page.get_by_role("button", name="回到上一版", exact=True)
    attempts = []
    page.on("request", lambda req: attempts.append(req) if req.url.endswith("/theme/undo") else None)

    def offline(route):
        if route.request.method == "PATCH":
            route.fulfill(status=503, json={"error": {"message": "模拟保存失败"}})
        else:
            route.continue_()

    page.route("**/content-editor", offline)
    edited = "我在第6座桥边等到天黑。"
    field.fill(edited)
    undo.click()
    pw.expect(page.locator(".toast-error")).to_contain_text("正文未保存")
    pw.expect(page.locator("[data-current-theme]")).to_have_attribute("data-current-theme", "pop_poster")
    pw.expect(field).to_have_text(edited)
    pw.expect(field).to_be_in_viewport(ratio=0.9)
    assert not attempts

    page.unroute("**/content-editor", offline)
    change_theme(page, pw, undo, "structured_grid")
    pw.expect(field).to_be_in_viewport(ratio=0.9)
    pw.expect(field).to_have_text(edited)
    assert len(attempts) == 1


@pytest.mark.parametrize("width,height", [(1100, 768), (1024, 768), (768, 1024), (390, 844)])
def test_single_column_opens_on_the_article_and_returns_from_the_picker(reading_desk, width, height):
    page, pw = reading_desk
    page.set_viewport_size({"width": width, "height": height})
    page.reload(wait_until="networkidle")
    pw.expect(page.get_by_role("tab", name="内容校对")).to_have_attribute("aria-selected", "true")
    toggle = page.get_by_role("button", name="更换主题")
    frame = page.locator("iframe.preview-frame")
    choices = page.get_by_role("region", name="主题小卡")
    pw.expect(choices).to_be_hidden()
    pw.expect(frame).to_be_in_viewport(ratio=0.98)
    box = frame.bounding_box()
    assert box["height"] >= height * 0.5
    assert abs(frame.evaluate("el => el.closest('.article-preview-frame-slot').clientHeight") - box["height"]) < 2
    proof = page.frame_locator("iframe.preview-frame")
    paragraph = proof.get_by_role("textbox").filter(has_text="我在第6座桥边")
    paragraph.evaluate("el => el.scrollIntoView({block:'center',behavior:'instant'})")
    toggle.click()
    pw.expect(choices).to_be_visible()
    card = choices.locator('button[data-theme="pop_poster"]')
    change_theme(page, pw, card, "pop_poster")
    pw.expect(toggle).to_be_focused()
    pw.expect(choices).to_be_hidden()
    pw.expect(paragraph).to_be_in_viewport(ratio=0.9)
    change_theme(page, pw, page.get_by_role("button", name="回到上一版"), "structured_grid")
    pw.expect(paragraph).to_be_in_viewport(ratio=0.9)


def test_phone_preview_keeps_the_device_and_returns_to_editable_proof(reading_desk):
    page, pw = reading_desk
    pw.expect(page.get_by_role("tab", name="手机预览")).to_have_attribute("aria-selected", "true")
    frame = page.locator("iframe.preview-frame")
    proof = page.frame_locator("iframe.preview-frame")
    pw.expect(proof.locator("html")).to_have_attribute("data-workbench-preview-mode", "mobile")
    pw.expect(page.locator(".preview-editing-note")).to_have_count(0)
    pw.expect(page.locator(".article-preview-toolbar button")).to_have_count(2)
    device = page.locator("iphone-16-max")
    pw.expect(device).to_have_attribute("data-preview-mode", "mobile")
    page.evaluate("window.originalProof = document.querySelector('iframe.preview-frame').contentDocument")
    for width, height, expected in [(1366, 768, 588), (1440, 900, 720), (1920, 1080, 880),
                                    (1101, 1080, 880), (390, 844, None), (844, 390, None)]:
        page.set_viewport_size({"width": width, "height": height})
        if expected:
            shell = page.locator(".mobile-device-shell")
            pw.expect(shell).to_have_css("height", f"{expected}px")
            pw.expect(shell).to_be_in_viewport(ratio=0.99)
        page.wait_for_function("document.querySelector('iframe.preview-frame').getBoundingClientRect().height > 150")
        pw.expect(device.locator(".frame")).to_be_visible()
        pw.expect(device.locator(".wechat-action-bar")).to_be_visible()
        assert frame.evaluate("el => el.contentDocument === window.originalProof && el.contentWindow.innerWidth === 405")
        pw.expect(proof.locator('[contenteditable="true"]')).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_role("tab", name="内容校对").click()
    pw.expect(proof.locator("html")).to_have_attribute("data-workbench-preview-mode", "proof")
    pw.expect(proof.get_by_role("textbox").first).to_be_editable()
    pw.expect(page.locator(".preview-editing-note")).to_be_visible()
    pw.expect(device.locator(".frame")).to_be_hidden()
    page.set_viewport_size({"width": 1440, "height": 900})
    pw.expect(proof.get_by_role("textbox").first).to_be_editable()


def test_mobile_proof_round_trip_keeps_middle_paragraph_and_article_end(reading_desk):
    page, pw = reading_desk
    proof = page.frame_locator("iframe.preview-frame")
    for number in (6, 10):
        paragraph = proof.get_by_text(f"我在第{number}座桥边", exact=False).first
        paragraph.evaluate("el => el.scrollIntoView({block:'center', behavior:'instant'})")
        pw.expect(paragraph).to_be_in_viewport(ratio=0.9)
        for tab, mode in (("内容校对", "proof"), ("手机预览", "mobile")):
            page.get_by_role("tab", name=tab).click()
            pw.expect(proof.locator("html")).to_have_attribute("data-workbench-preview-mode", mode)
            # Measure after the iframe and the phone frame have both resized.
            page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
            pw.expect(paragraph).to_be_in_viewport(ratio=0.9)
