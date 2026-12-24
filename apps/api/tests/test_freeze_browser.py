"""Browser regression for the autosave/freeze boundary; never calls WeChat."""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from browser_server import browser_server
from test_api_workflow import _prepare_publication_ready_task
from visual_director.image_provider import ManualImageProvider
from visual_director.main import create_app


@pytest.fixture
def publication_page(tmp_path, monkeypatch):
    required = os.environ.get("WVD_REQUIRE_PILOT_BROWSER") == "1"
    if required:
        from playwright import sync_api as playwright
    else:
        playwright = pytest.importorskip("playwright.sync_api")
    root = Path(__file__).resolve().parents[3]
    dist = Path(os.environ.get("VISUAL_DIRECTOR_WEB_DIST") or root / "apps/web/dist")
    if not (dist / "index.html").is_file():
        if required:
            pytest.fail("Build workbench before browser integration test")
        pytest.skip("Build workbench before browser integration test")
    for key in ("WECHAT_APP_ID", "WECHAT_APP_SECRET"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("VISUAL_DIRECTOR_ENV_FILE", str(tmp_path / "synthetic.env"))
    monkeypatch.setenv("VISUAL_DIRECTOR_THEME_PACK_DIR", str(tmp_path / "packs"))
    monkeypatch.setenv("VISUAL_DIRECTOR_WEB_DIST", str(dist.resolve()))
    app = create_app(str(tmp_path / "freeze-browser.db"), image_provider=ManualImageProvider())
    with TestClient(app) as client:
        task, _ = _prepare_publication_ready_task(client)
    task_id = task["id"]
    try:
        with browser_server(app) as origin, playwright.sync_playwright() as runner:
            try:
                browser = runner.chromium.launch(headless=True)
            except playwright.Error as exc:
                if required:
                    raise
                pytest.skip(f"Chromium unavailable: {exc}")
            try:
                context = browser.new_context(viewport={"width": 1440, "height": 960})
                page = context.new_page()
                page.goto(f"{origin}/tasks/{task_id}", wait_until="networkidle")
                yield page, playwright, f"{origin}/api/v1/article-tasks/{task_id}"
            finally:
                browser.close()
    finally:
        app.state.repository.connection.close()


def test_freeze_flushes_latest_edit_and_stops_if_autosave_fails(publication_page):
    page, playwright, task_url = publication_page
    page.get_by_role("tab", name="内容校对", exact=True).click()
    timeline = []
    induced_failure = True

    def save_gate(route):
        if route.request.method != "PATCH":
            route.continue_()
            return
        timeline.append("start-autosave")
        if induced_failure:
            route.fulfill(status=503, json={"error": {"message": "合成自动保存失败"}})
        else:
            time.sleep(0.30)
            response = route.fetch()
            timeline.append("autosave-complete")
            route.fulfill(response=response)

    def freeze_gate(route):
        if route.request.method == "POST":
            timeline.append("freeze")
        route.continue_()

    page.route("**/content-editor", save_gate)
    page.route("**/publication-revisions", freeze_gate)
    frame = page.frame_locator('iframe[title$="公众号移动端预览"]')
    paragraph = frame.locator('p[data-workbench-inline-block-id][contenteditable="true"]').first
    save = page.get_by_role("button", name="保存最终版本", exact=True)
    playwright.expect(save).to_be_enabled()
    paragraph.fill("这句必须和最终版本一起保存。", timeout=8000)
    save.click()
    playwright.expect(page.get_by_text("正文还未保存，请先重试保存正文，再交付最终版本。")).to_be_visible()
    assert "freeze" not in timeline
    induced_failure = False
    with page.expect_response(lambda item: item.url.endswith("/publication-revisions") and item.request.method == "POST") as event:
        save.click()
    response = event.value
    assert response.status == 201, response.text()
    assert timeline[-3:] == ["start-autosave", "autosave-complete", "freeze"]
    assert response.request.post_data_json["expected_content_revision"] == 1
    revision_id = response.json()["revision"]["id"]
    frozen = page.request.get(f"{task_url.rsplit('/article-tasks/', 1)[0]}/publication-revisions/{revision_id}/content")
    assert "这句必须和最终版本一起保存。" in frozen.text()
    # Resuming from a frozen edition is an explicit edit, not a fresh review.
    frozen_view = page.locator(".frozen-preview-workspace")
    playwright.expect(frozen_view.get_by_role("tab", name="内容校对")).to_have_attribute("aria-selected", "true")
    frozen_frame = frozen_view.frame_locator("iframe")
    playwright.expect(frozen_frame.get_by_text("这句必须和最终版本一起保存。")).to_be_visible()
    playwright.expect(frozen_frame.locator('[contenteditable="true"]')).to_have_count(0)
    page.get_by_role("button", name="返回工作台继续修改", exact=True).click()
    desk = page.locator(".preview-workspace")
    playwright.expect(desk.get_by_role("tab", name="内容校对")).to_have_attribute("aria-selected", "true")
    playwright.expect(paragraph).to_be_editable()
    playwright.expect(paragraph).to_have_text("这句必须和最终版本一起保存。")


def _edit_metadata(page):
    page.get_by_label("展开发布详情").click()
    page.get_by_text("可选：公众号草稿信息").click()
    return page.get_by_label("作者（最多 8 个字符）"), page.get_by_label("摘要"), page.get_by_label("原文链接")


def _draft(page, url):
    return page.request.get(url).json()["task"]["publication_draft_metadata"]


def _hold_first_metadata_save(page, url):
    held, writes = [], []

    def delay_first(route):
        writes.append(route.request.post_data_json)
        if not held:
            held.append(route)
        else:
            route.continue_()

    page.route(url + "/publication-draft", delay_first)
    return held, writes


def test_clearing_saved_author_survives_reload_and_working_copy(publication_page):
    page, pw, url = publication_page
    author, _, _ = _edit_metadata(page)
    pw.expect(author).to_have_value("")
    with page.expect_response(url + "/publication-draft") as first:
        author.fill("林一")
    assert first.value.json()["metadata"]["author"] == "林一"
    pw.expect(page.locator(".autosave-saved")).to_have_count(1)
    author.clear()
    pw.expect(page.locator(".autosave-saved")).to_have_count(1)
    assert _draft(page, url)["author"] == ""
    page.reload(wait_until="networkidle")
    author, _, _ = _edit_metadata(page)
    pw.expect(author).to_have_value("")
    page.get_by_label("展开发布详情").click()
    # Intercept browser writing, not backend rendering. Don't touch the OS clipboard.
    page.evaluate("() => Object.defineProperty(navigator.clipboard, 'write', {value:async () => {}})")
    with page.expect_response(url + "/clipboard?*") as copied:
        page.get_by_role("button", name="复制图文", exact=True).click()
    assert copied.value.ok, copied.value.text()
    assert "林一" not in copied.value.json()["html"]
    assert _draft(page, url)["author"] == ""


def test_digest_and_link_return_to_opening_values_after_slow_save(publication_page):
    page, pw, url = publication_page
    original = dict(_draft(page, url), digest="摘要甲", content_source_url="https://example.com/a")
    assert page.request.patch(url + "/publication-draft", data=original).ok
    page.reload(wait_until="networkidle")
    _, digest, link = _edit_metadata(page)
    held, writes = _hold_first_metadata_save(page, url)
    with page.expect_request(url + "/publication-draft"):
        digest.fill("摘要乙")
        link.fill("https://example.com/b")
    digest.fill(original["digest"])
    link.fill(original["content_source_url"])
    page.wait_for_timeout(800)  # let the next debounce expire while the previous save is blocked
    assert len(writes) == 1
    held[0].continue_()
    pw.expect(page.locator(".autosave-saved")).to_have_count(1)
    assert _draft(page, url) == original
    middle = dict(original, digest="摘要乙", content_source_url="https://example.com/b")
    assert writes == [dict(middle, expected_metadata=original), dict(original, expected_metadata=middle)]
    page.reload(wait_until="networkidle")
    _, digest, link = _edit_metadata(page)
    pw.expect(digest).to_have_value(original["digest"])
    pw.expect(link).to_have_value(original["content_source_url"])


def test_freeze_joins_slow_metadata_save_and_uses_latest_fields(publication_page):
    page, pw, url = publication_page
    author, digest, _ = _edit_metadata(page)
    held, writes = _hold_first_metadata_save(page, url)
    freezes = []
    page.on("request", lambda req: freezes.append(req)
            if req.method == "POST" and req.url.endswith("/publication-revisions") else None)
    with page.expect_request(url + "/publication-draft"):
        author.fill("林一")
    author.clear()
    digest.fill("最终摘要")
    page.get_by_role("checkbox", name="在正文中显示封面图（草稿设置）").uncheck()
    page.get_by_role("button", name="保存最终版本", exact=True).click()
    page.wait_for_timeout(800)
    assert len(writes) == 1 and not freezes
    with page.expect_response(lambda r: r.url == url + "/publication-revisions" and r.request.method == "POST") as frozen:
        held[0].continue_()
    assert frozen.value.status == 201, frozen.value.text()
    expected = dict(author="", digest="最终摘要", content_source_url="", show_cover_pic=False)
    before = dict(expected, author="林一", digest="", show_cover_pic=True)
    assert len(writes) == 2 and writes[-1] == dict(expected, expected_metadata=before)
    assert _draft(page, url) == expected
    assert frozen.value.request.post_data_json["metadata"] == expected
    metadata = frozen.value.json()["revision"]["metadata"]
    assert {key: metadata[key] for key in expected} == expected
    pw.expect(page.locator(".publication-metadata-ledger")).to_contain_text("最终摘要")


def test_failed_metadata_save_keeps_local_fields_and_prevents_freeze(publication_page):
    page, pw, url = publication_page
    author, _, _ = _edit_metadata(page)
    page.route(url + "/publication-draft", lambda route: route.fulfill(status=503, json={"error": {"message": "合成保存失败"}}))
    save = page.get_by_role("button", name="保存最终版本", exact=True)
    with page.expect_response(url + "/publication-draft") as failed:
        author.fill("林一")
        save.click()
    assert failed.value.status == 503
    pw.expect(save).to_be_enabled()
    pw.expect(page.locator(".autosave-error")).to_have_count(1)
    pw.expect(author).to_have_value("林一")
    assert page.request.get(url + "/publication-revisions").json()["items"] == []
    page.unroute(url + "/publication-draft")
    with page.expect_response(lambda r: r.url == url + "/publication-revisions" and r.request.method == "POST") as frozen:
        save.click()
    assert frozen.value.json()["revision"]["metadata"]["author"] == "林一"


def _lose_receipt(route):
    assert route.fetch().ok
    route.fulfill(status=503, json={"error": {"message": "合成回执丢失"}})


def test_lost_receipt_still_saves_clear_with_browser_storage_disabled(publication_page):
    page, pw, url = publication_page
    author, _, _ = _edit_metadata(page)
    page.evaluate("() => Object.defineProperty(window, 'localStorage', {get(){throw Error('disabled')}})")
    page.route(url + "/publication-draft", _lose_receipt, times=1)
    author.fill("林一")
    pw.expect(page.locator(".autosave-error")).to_have_count(1)
    assert _draft(page, url)["author"] == "林一"
    warning = page.get_by_text("浏览器无法暂存发布信息，保存成功前请勿离开。")
    pw.expect(warning).to_be_visible()
    with page.expect_response(url + "/publication-draft") as latest:
        author.clear()
    assert latest.value.json()["metadata"]["author"] == ""
    assert latest.value.request.post_data_json["expected_metadata"]["author"] == "林一"
    pw.expect(warning).not_to_be_visible()
    assert _draft(page, url)["author"] == ""


def test_two_tabs_cannot_overwrite_another_authors_metadata(publication_page):
    page, pw, url = publication_page
    original = _draft(page, url)
    other = page.context.new_page()
    other.goto(page.url, wait_until="networkidle")
    other_author, _, _ = _edit_metadata(other)
    author, digest, _ = _edit_metadata(page)
    with other.expect_response(url + "/publication-draft") as saved:
        other_author.fill("林一")
    assert saved.value.ok
    other.close()
    with page.expect_response(url + "/publication-draft") as stale:
        digest.fill("留住我的摘要")
    assert stale.value.status == 409, stale.value.text()
    assert stale.value.request.post_data_json["expected_metadata"] == original
    pw.expect(digest).to_have_value("留住我的摘要")
    pw.expect(page.get_by_role("button", name="保存最终版本", exact=True)).to_be_disabled()
    assert _draft(page, url) == dict(original, author="林一")
    page.get_by_role("button", name="查看新版发布信息").click()
    page.wait_for_load_state("networkidle")
    pw.expect(author).to_have_value("林一")
    pw.expect(digest).to_have_value("")
    pw.expect(page.get_by_text("留住我的摘要", exact=False)).to_be_visible()
    pw.expect(page.get_by_role("button", name="恢复并保存发布信息")).to_be_visible()
    assert _draft(page, url) == dict(original, author="林一")


def test_lost_receipt_does_not_authorize_overwriting_a_newer_draft(publication_page):
    page, pw, url = publication_page
    author, _, _ = _edit_metadata(page)
    page.route(url + "/publication-draft", _lose_receipt, times=1)
    author.fill("林一")
    pw.expect(page.locator(".autosave-error")).to_have_count(1)
    before = _draft(page, url)
    updated = dict(before, digest="后来确认的摘要")
    assert page.request.patch(url + "/publication-draft", data=dict(updated, expected_metadata=before)).ok
    with page.expect_response(url + "/publication-draft") as latest:
        author.clear()
    assert latest.value.status == 409
    pw.expect(page.get_by_role("button", name="查看新版发布信息")).to_be_visible()
    pw.expect(author).to_have_value("")
    assert _draft(page, url) == updated


@pytest.mark.parametrize("leave", ("reload", "close", "history"))
def test_unacknowledged_metadata_can_be_recovered_after_leaving(publication_page, leave):
    page, pw, url = publication_page
    author, _, _ = _edit_metadata(page)
    article = page.url
    author.fill("林一")
    if leave == "reload":
        page.reload(wait_until="networkidle")
    elif leave == "close":
        context = page.context
        page.close()
        page = context.new_page()
        page.goto(article, wait_until="networkidle")
    else:
        page.get_by_role("link", name="最近任务").click()
        page.wait_for_url("**/tasks")
        page.goto(article, wait_until="networkidle")
    assert _draft(page, url)["author"] == ""
    recover = page.get_by_role("button", name="恢复并保存发布信息")
    pw.expect(recover).to_be_visible()
    with page.expect_response(url + "/publication-draft"):
        recover.click()
    pw.expect(page.get_by_label("作者（最多 8 个字符）")).to_have_value("林一")
    assert _draft(page, url)["author"] == "林一"
    page.reload(wait_until="networkidle")
    pw.expect(recover).to_have_count(0)


def test_metadata_after_cover_change_uses_current_version_and_keeps_old_copy_separate(publication_page):
    page, pw, url = publication_page
    original = page.request.get(url).json()["task"]
    page.get_by_role("tab", name="文章封面").click()
    page.get_by_role("button", name="直接使用主题封面").click()
    pw.expect(page.get_by_text("已采用主题封面", exact=False)).to_be_visible()
    task = page.request.get(url).json()["task"]
    assert task["version"] > original["version"]
    author, _, _ = _edit_metadata(page)
    author.fill("林一")
    page.reload(wait_until="networkidle")
    recover = page.get_by_role("button", name="恢复并保存发布信息")
    pw.expect(recover).to_be_visible()
    pw.expect(page.get_by_text(f"第 {task['version']} 版", exact=False)).to_be_visible()
    # The author changes the cover again before choosing what to do with the copy.
    page.get_by_label("展开发布详情").click()
    page.get_by_role("tab", name="文章封面").click()
    page.get_by_role("button", name="直接使用主题封面").click()
    pw.expect(page.get_by_text("已采用主题封面", exact=False)).to_be_visible()
    page.reload(wait_until="networkidle")
    pw.expect(page.get_by_text(f"旧版副本 · 第 {task['version']} 版", exact=False)).to_be_visible()
    pw.expect(author).to_have_value("")
    assert _draft(page, url)["author"] == ""
    page.get_by_role("button", name="丢弃副本").click()
    page.reload(wait_until="networkidle")
    pw.expect(recover).to_have_count(0)
