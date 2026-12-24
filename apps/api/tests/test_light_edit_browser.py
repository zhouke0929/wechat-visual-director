"""Read, compare and restore the actual first plan. No live services or credentials."""
import httpx
import pytest

from test_backup_catalog import isolated_app  # noqa: F401
from test_light_edit_workflow import FIRST, FIRST_NEW, SECOND, THIRD, _create, _editor, _manual, _plan, _url
from test_settings_backups_browser import settings_page  # noqa: F401


@pytest.fixture
def review(settings_page):
    page, pw, _ = settings_page
    with httpx.Client(base_url=page.url.removesuffix("/settings"), trust_env=False) as client:
        url = _url(_create(client))
        _plan(client, url).raise_for_status()
        page.goto(url.replace("/api/v1/article-tasks/", "/tasks/"), wait_until="networkidle")
        yield page, pw.expect, page.get_by_role("dialog", name="文字调整"), client, url


@pytest.mark.parametrize("width", [1440, 375])
def test_compare_cancel_and_restore_from_the_reading_desk(review, width):
    page, expect, dialog, client, url = review
    page.set_viewport_size({"width": width, "height": 850})
    page.reload(wait_until="networkidle")
    entry = page.locator(".light-edit-entry")
    expect(entry).to_contain_text("3 处")
    assert entry.bounding_box()["x"] + entry.bounding_box()["width"] <= width
    entry.focus()
    page.keyboard.press("Enter")
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text(FIRST_NEW)
    expect(dialog).to_contain_text(FIRST)
    assert dialog.evaluate("e => e.scrollWidth <= e.clientWidth && e.getBoundingClientRect().right <= innerWidth")
    original = _editor(client, url)
    one = dialog.get_by_role("button", name="恢复原句").first
    one.click()
    page.keyboard.press("Escape")
    expect(dialog).to_be_visible()
    expect(one).to_be_enabled()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    assert _editor(client, url) == original

    entry.click()
    one.click()
    dialog.get_by_role("button", name="确认恢复").click()
    expect(entry).to_contain_text("2 处")
    dialog.get_by_role("button", name="全部恢复").click()
    dialog.get_by_role("button", name="确认恢复").click()
    expect(dialog).to_be_hidden()
    expect(entry).to_have_count(0)
    assert page.evaluate("document.body.style.overflow !== 'hidden'")
    page.reload(wait_until="networkidle")
    expect(entry).to_have_count(0)
    assert _editor(client, url)["revision"] == original["revision"] + 2
    frame = page.frame_locator("iframe.preview-frame")
    for original in (FIRST, SECOND, THIRD):
        expect(frame.locator("body")).to_contain_text(original)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_newer_proof_cannot_be_overwritten_by_an_open_dialog(review):
    page, expect, dialog, client, url = review
    page.locator(".light-edit-entry").click()
    dialog.get_by_role("button", name="全部恢复").click()
    _manual(client, url, _editor(client, url), 0, "另一窗口的改动。")
    confirm = dialog.get_by_role("button", name="确认恢复")
    confirm.click()
    expect(dialog.get_by_role("alert")).to_be_visible()
    expect(confirm).to_be_disabled()
    current = _editor(client, url)
    assert [e["status"] for e in current["light_edits"]] == ["manual", "active", "active"]
    assert "另一窗口的改动。" in client.get(current["preview_url"]).text


def test_failed_manual_save_retries_before_restore_and_refreshes_the_frame(review):
    page, expect, dialog, client, url = review
    page.get_by_role("tab", name="内容校对").click()
    frame = page.frame_locator("iframe.preview-frame")
    first = frame.get_by_role("textbox").filter(has_text=FIRST_NEW)
    entry = page.locator(".light-edit-entry")
    def offline(route):
        if route.request.method == "PATCH":
            route.fulfill(status=503, json={"error": {"message": "暂时不能保存"}})
        else:
            route.continue_()

    page.route("**/content-editor", offline)
    first.fill("手工改写的第一段。")
    with page.expect_response(lambda r: r.request.method == "PATCH" and r.status == 503):
        entry.click()
    expect(dialog).to_be_hidden()
    page.unroute("**/content-editor", offline)
    entry.click()
    expect(dialog).to_contain_text("已手动修改")
    dialog.get_by_role("button", name="全部恢复").click()
    dialog.get_by_role("button", name="确认恢复").click()
    expect(dialog).to_be_hidden()
    for text in ("手工改写的第一段。", SECOND, THIRD):
        expect(frame.locator("body")).to_contain_text(text)
    assert [e["status"] for e in _editor(client, url)["light_edits"]] == ["manual", "restored", "restored"]
