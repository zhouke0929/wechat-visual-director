"""Rejoin an isolated Workbench after a second browser client edits the same task."""

import httpx
import pytest

from test_api_workflow import _png_bytes
from test_image_source_binding import article, returned
from test_inline_blur_browser import blur_task, live_page  # noqa: F401 - shared app fixtures
from test_inline_integrity_browser import blur, content, local_body_keys, offline, paragraph, saved
from visual_director.image_provider import MockImageProvider


REMOTE = "另一端已经保存了这句话。"
LOCAL = "这句只在我的窗口里。"
NOTICE = '.workbench-return-notice[role="status"]'


def other_editor(page):
    # Browser.new_page creates an independent context, including its own localStorage.
    peer = page.context.browser.new_page(viewport=page.viewport_size)
    peer.goto(page.url, wait_until="networkidle")
    return peer


def return_to(page):
    page.bring_to_front()
    # Headless Chromium keeps both contexts focused even on bring_to_front.
    page.evaluate("window.dispatchEvent(new FocusEvent('focus'))")


def test_agent_returns_body_and_cover_while_instruction_dialog_is_open(blur_task, live_page):
    page, pw = live_page
    base = blur_task[0]
    with httpx.Client(base_url=base, trust_env=False) as agent:
        url, plan = article(agent)
        before = agent.get(url).json()
        page.goto(base + before["review_path"], wait_until="networkidle")
        page.get_by_role("tab", name="配图审核").click()
        page.get_by_role("button", name="让 Agent 配图").click()
        body, = agent.get(plan + "/host-image-context").json()["requests"]
        returned(agent, plan, body).raise_for_status()
        cover, = agent.get(plan + "/host-image-context?asset_type=cover").json()["requests"]
        agent.post(plan + "/cover-candidates/host-import", data={
            key: cover[key] for key in ("request_id", "expected_plan_revision", "expected_cover_candidate_count")
        }, files={"image_file": ("cover.png", _png_bytes(), "image/png")}).raise_for_status()
        after = agent.get(url).json()
        assert before["delivery_guard"] == after["delivery_guard"]
        return_to(page)
        pw.expect(page.locator(NOTICE)).to_contain_text("查看封面")
        pw.expect(page.locator("dialog.host-image-dialog")).to_be_visible()
        page.keyboard.press("Escape")
        page.locator(NOTICE).get_by_text("查看封面").click()
        card = page.locator(".cover-contact-sheet article")
        pw.expect(card).to_be_focused()
        pw.expect(card).to_be_in_viewport(ratio=0.5)
        page.locator(NOTICE).get_by_text("查看配图").click()
        pw.expect(page.locator(".candidate-preview-button")).to_be_focused()
        pw.expect(page.locator(NOTICE)).to_have_count(0)
        assert not agent.get(plan + "/cover-candidates").json()["selected_cover"]
        assert not agent.get(plan + "/image-slots").json()["items"][0]["state"]["selected_candidate_id"]


def save_elsewhere(page, pw):
    peer = other_editor(page)
    peer.get_by_role("tab", name="内容校对", exact=True).click()
    paragraph(peer).fill(REMOTE)
    blur(peer)
    peer.locator('button[data-theme="structured_grid"]').click()
    pw.expect(peer.locator("[data-current-theme]")).to_have_attribute("data-current-theme", "structured_grid")


def test_own_saved_edit_is_not_an_external_change(blur_task, live_page):
    page, pw = live_page
    paragraph(page).fill(LOCAL)
    blur(page)
    page.wait_for_load_state("networkidle")
    pw.expect(paragraph(page)).to_have_text(LOCAL)
    reads = []
    page.on("request", lambda r: reads.append(r.url) if r.method == "GET" else None)
    with page.expect_response("**/cover-candidates"):
        return_to(page)
    page.wait_for_load_state("networkidle")
    pw.expect(page.locator(NOTICE)).to_have_count(0)
    assert not any("/render-artifacts/" in url or "/content-editor" in url for url in reads)


def test_unfinished_input_method_text_stays_in_the_original_frame(blur_task, live_page):
    page, pw = live_page
    save_elsewhere(page, pw)
    field = paragraph(page)
    field.click()
    field.evaluate("""node => {
        node.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true }));
        node.textContent = '正在选字';
        node.dispatchEvent(new InputEvent('input', { bubbles: true, isComposing: true }));
    }""")
    # The preview still owns focus. A tab becoming visible is a return; a
    # top-level focus event alone would just be a click out of the frame.
    with page.expect_response("**/content-editor"):
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    pw.expect(page.locator(NOTICE)).to_contain_text("已保留")
    pw.expect(field).to_have_text("正在选字")
    assert content(blur_task, page) == REMOTE


def test_temporary_read_failure_keeps_the_proof_until_next_return(blur_task, live_page):
    page, pw = live_page
    before = paragraph(page).inner_text()
    save_elsewhere(page, pw)
    page.route("**/cover-candidates", lambda route: route.fulfill(status=503), times=1)
    with page.expect_response(lambda r: r.status == 503):
        return_to(page)
    page.wait_for_load_state("networkidle")
    pw.expect(paragraph(page)).to_have_text(before)
    pw.expect(page.locator(NOTICE)).to_have_count(0)
    return_to(page)
    pw.expect(paragraph(page)).to_have_text(REMOTE)


def test_clean_return_updates_preview_and_theme_then_edits_the_new_revision(blur_task, live_page):
    page, pw = live_page
    save_elsewhere(page, pw)
    return_to(page)
    pw.expect(paragraph(page)).to_have_text(REMOTE)
    pw.expect(page.locator("[data-current-theme]")).to_have_attribute("data-current-theme", "structured_grid")
    paragraph(page).fill(LOCAL)
    blur(page)
    assert content(blur_task, page) == LOCAL


def assert_preserved(blur_task, page, pw):
    pw.expect(page.locator(NOTICE)).to_contain_text("已保留")
    pw.expect(paragraph(page)).to_have_text(LOCAL)
    pw.expect(page.locator("[data-current-theme]")).to_have_attribute("data-current-theme", "pop_poster")
    assert local_body_keys(page)
    assert content(blur_task, page) == REMOTE


def test_return_preserves_local_words_after_failed_save(blur_task, live_page):
    page, pw = live_page
    page.route("**/content-editor", offline)
    with page.expect_response(lambda r: saved(r) and r.status == 503):
        paragraph(page).fill(LOCAL)
        page.locator(".preview-simulation-note").click()
    pw.expect(page.locator(".preview-editing-note")).to_have_attribute("data-state", "error")
    save_elsewhere(page, pw)
    return_to(page)
    assert_preserved(blur_task, page, pw)


def test_typing_during_return_keeps_old_save_guard(blur_task, live_page):
    page, pw = live_page
    save_elsewhere(page, pw)

    def type_before_response(route):
        assert route.request.method == "GET"
        response = route.fetch()
        paragraph(page).fill(LOCAL)
        route.fulfill(response=response)

    page.route("**/content-editor", type_before_response, times=1)
    with page.expect_response(saved, timeout=6000) as autosave:
        return_to(page)
    assert autosave.value.status == 409
    assert_preserved(blur_task, page, pw)


@pytest.fixture
def local_images(monkeypatch):
    class LocalProvider(MockImageProvider):
        provider = "images_api"

    monkeypatch.setattr("test_inline_blur_browser.ManualImageProvider", LocalProvider)


@pytest.mark.parametrize("already_reviewing", [False, True], ids=["from-themes", "from-images"])
def test_return_locates_new_candidate_without_accepting_it(local_images, blur_task, live_page, already_reviewing):
    page, pw = live_page
    base = blur_task[0]
    with httpx.Client(base_url=base, trust_env=False) as client:
        url, plan = article(client, steps=True)
        review_path = client.get(url).json()["review_path"]
    slots = base + plan + "/image-slots"
    page.goto(base + review_path, wait_until="networkidle")
    images = page.get_by_role("tab", name="配图审核")
    if already_reviewing:
        images.click()
        first_action = page.get_by_role("button", name="跳过此处", exact=True).first
        first_action.focus()
    proof = page.frame_locator("iframe.preview-frame").locator("body").element_handle()
    peer = other_editor(page)
    peer.get_by_role("tab", name="配图审核").click()
    # Use the second slot so simply switching panels isn't enough to reveal the new image.
    generate = peer.get_by_role("button", name="生成图片", exact=True)
    pw.expect(generate).to_have_count(2)
    with peer.expect_response(slots + "/*/generate") as generated:
        generate.nth(1).click()
    assert generated.value.ok, generated.value.text()
    candidate, = generated.value.json()["image_slot"]["candidates"]
    return_to(page)
    view = page.locator(NOTICE).get_by_role("button", name="查看配图")
    pw.expect(view).to_be_visible()
    pw.expect(images).to_have_attribute("aria-selected", "true" if already_reviewing else "false")
    if already_reviewing:
        pw.expect(first_action).to_be_focused()
        pw.expect(page.get_by_role("dialog", name="图片大图审核")).to_have_count(0)
    assert proof.evaluate("body => body.isConnected"), "A new candidate must not replace the preview"
    view.click()
    pw.expect(images).to_have_attribute("aria-selected", "true")
    image = page.get_by_role("img", name="氛围概念图候选 1")
    pw.expect(page.get_by_role("button").filter(has=image)).to_be_focused()
    pw.expect(image).to_be_in_viewport(ratio=0.5)
    assert image.get_attribute("src").endswith(candidate["content_url"])
    _, slot = page.request.get(slots).json()["items"]
    assert not slot["state"]["selected_candidate_id"]
