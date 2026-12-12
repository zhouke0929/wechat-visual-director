"""Real local-operator cleanup, with a second client that can resume the same draft."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from test_backup_catalog import isolated_app  # noqa: F401 - isolate main before its first import
from test_settings_backups_browser import make_backups, settings_page  # noqa: F401
from visual_director.data_recovery import DATASET_DATABASE


TASKS = "/api/v1/article-tasks"
PREVIEW = "/api/v1/settings/unfinished/preview"
CLEANUP = "/api/v1/settings/unfinished/cleanup"


@pytest.fixture
def agent(settings_page):
    page, _, _ = settings_page
    return page.request


def import_note(agent, title, *, with_cover=False):
    """Import through the application, not by fabricating database rows."""
    from visual_director import repository

    old = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(repository, "utc_now", lambda: old)
        response = agent.post(TASKS, multipart={
            "markdown_file": {"name": "note.md", "mimeType": "text/markdown",
                              "buffer": f"# {title}\n\n枝头的花开了。".encode()},
        })
        assert response.ok, response.text()
        task = response.json()["task"]
        if with_cover:
            from test_api_workflow import _png_bytes

            upload = agent.post(
                f'{TASKS}/{task["id"]}/preflight/findings/missing_cover/replace-asset',
                multipart={
                    "expected_task_version": str(task["version"]),
                    "image_file": {"name": "cover.png", "mimeType": "image/png", "buffer": _png_bytes()},
                },
            )
            assert upload.ok, upload.text()
    return task["id"]


def show_drafts(page):
    with page.expect_response("**" + PREVIEW) as response:
        page.get_by_role("button", name="查看占用").press("Enter")
    assert response.value.ok and response.value.request.headers["x-settings-intent"] == "local-operator"
    section = page.get_by_role("region", name="未完成稿")
    section.get_by_role("button", name="选择未完成稿").press("Enter")
    return section, response.value.json()


def select_note(section, title):
    section.get_by_role("checkbox", name=title, exact=True).press("Space")


def test_only_explicit_selection_is_removed_and_backups_and_history_are_separate(settings_page, agent, tmp_path):
    page, pw, _ = settings_page
    assert not page.evaluate("url => performance.getEntriesByType('resource').some(r => r.name.endsWith(url))", PREVIEW)
    chosen = import_note(agent, "清理的稿件")
    kept = import_note(agent, "继续保留")
    backups = make_backups(page, tmp_path)  # also creates one fresh, protected import
    before = {b: (b / DATASET_DATABASE).read_bytes() for b in backups}
    writes = []
    page.on("request", lambda r: writes.append(r) if r.method == "POST" else None)
    section, preview = show_drafts(page)
    assert preview["total_count"] == 3 and preview["protected_count"] == 1
    assert {row["task_id"] for row in preview["items"]} == {chosen, kept}
    pw.expect(section.get_by_role("checkbox")).to_have_count(2)
    pw.expect(section.locator("input:checked")).to_have_count(0)
    cleanup = section.get_by_role("button", name="清理所选")
    pw.expect(cleanup).to_be_disabled()
    select_note(section, "清理的稿件")
    dialog = page.get_by_role("dialog")
    cancel = dialog.get_by_role("button", name="取消")
    for key in ("Escape", "Enter"):
        cleanup.press("Enter")
        pw.expect(dialog).to_contain_text("清理的稿件")
        pw.expect(dialog).not_to_contain_text("继续保留")
        pw.expect(dialog).to_contain_text("无法撤销")
        pw.expect(cancel).to_be_focused()
        page.keyboard.press(key)
        pw.expect(dialog).to_be_hidden()
        pw.expect(cleanup).to_be_focused()
        assert not writes
    held = []
    page.route("**" + CLEANUP, lambda route: held.append(route), times=1)
    cleanup.press("Enter")
    with page.expect_request("**" + CLEANUP) as request:
        dialog.get_by_role("button", name="确认清理").press("Enter")
    assert request.value.headers["x-settings-intent"] == "local-operator"
    assert request.value.post_data_json == {
        "preview_token": preview["cleanup_token"], "task_ids": [chosen], "confirm": True,
    }
    pw.expect(cancel).to_be_disabled()
    page.keyboard.press("Escape")
    page.keyboard.press("Enter")
    pw.expect(dialog).to_be_visible()
    with page.expect_response("**" + PREVIEW) as after:
        held[0].continue_()
    assert [item["task_id"] for item in after.value.json()["items"]] == [kept]
    panel = page.get_by_role("region", name="本地数据管理")
    pw.expect(panel.get_by_role("button", name="收起", exact=True)).to_be_focused()
    pw.expect(panel).to_contain_text("已清理 1 篇未完成稿")
    assert len(writes) == 1
    assert agent.get(f"{TASKS}/{chosen}").status == 404
    assert agent.get(TASKS).json()["items"] == []
    assert {b: (b / DATASET_DATABASE).read_bytes() for b in backups} == before


def test_reading_context_after_preview_protects_the_whole_selection(settings_page, agent):
    page, pw, _ = settings_page
    resumed = import_note(agent, "继续排版")
    paused = import_note(agent, "仍未完成")
    section, _ = show_drafts(page)
    select_note(section, "仍未完成")
    select_note(section, "继续排版")
    section.get_by_role("button", name="清理所选").click()
    read = agent.get(f"{TASKS}/{resumed}/editorial-brief/context")
    assert read.ok
    assert read.json()["expected_task_version"] == 1
    with page.expect_response("**" + CLEANUP) as result, page.expect_response("**" + PREVIEW) as refreshed:
        page.get_by_role("dialog").get_by_role("button", name="确认清理").click()
    assert result.value.status == 409
    assert [row["task_id"] for row in refreshed.value.json()["items"]] == [paused]
    pw.expect(page.get_by_role("region", name="本地数据管理")).to_contain_text(result.value.json()["error"]["message"])
    section.get_by_role("button", name="选择未完成稿").click()
    pw.expect(section.get_by_role("checkbox")).not_to_be_checked()
    assert all(agent.get(f"{TASKS}/{task_id}").ok for task_id in (resumed, paused))


def test_read_retry_and_lost_receipt_never_resubmit_or_reset_settings(settings_page, agent):
    page, pw, backups = settings_page
    chosen = import_note(agent, "回执丢失")
    page.get_by_role("button", name="完整交付").click()
    model = page.get_by_label("Model ID")
    model.fill("unsaved-model")
    requests = []
    page.on("request", lambda r: requests.append(r.method) if r.url.endswith((PREVIEW, CLEANUP)) else None)

    def fail(route):
        route.fulfill(status=503, json={"error": {"message": "无法统计未完成稿"}})

    page.route("**" + PREVIEW, fail, times=2)
    page.get_by_role("button", name="查看占用").click()
    retry = page.get_by_role("button", name="重新加载未完成稿")
    pw.expect(page.get_by_text("暂无备份")).to_be_visible()
    with page.expect_response("**" + PREVIEW) as again:
        retry.click()
    assert again.value.status == 503
    retry.click()
    section = page.get_by_role("region", name="未完成稿")
    section.get_by_role("button", name="选择未完成稿").click()
    assert len(backups) == 1
    select_note(section, "回执丢失")
    section.get_by_role("button", name="清理所选").click()

    def lose_receipt(route):
        assert route.fetch().ok  # deletion committed, only the response is lost
        route.abort()

    page.route("**" + CLEANUP, lose_receipt, times=1)
    page.route("**" + PREVIEW, fail, times=1)
    page.get_by_role("dialog").get_by_role("button", name="确认清理").click()
    pw.expect(page.get_by_text("未能确认清理结果", exact=False)).to_be_visible()
    pw.expect(retry).to_be_enabled()
    with page.expect_response("**" + PREVIEW) as fresh:
        retry.click()
    assert fresh.value.json()["total_count"] == 0
    assert agent.get(f"{TASKS}/{chosen}").status == 404
    assert requests == ["GET", "GET", "GET", "POST", "GET", "GET"]
    pw.expect(model).to_have_value("unsaved-model")
    pw.expect(section.get_by_role("button", name="选择未完成稿")).to_have_count(0)


def test_locked_asset_reports_actual_progress(settings_page, agent, tmp_path, monkeypatch):
    page, pw, _ = settings_page
    draft = import_note(agent, "带图稿", with_cover=True)
    cover, = (tmp_path / "data/image-assets").glob("preflight-*")
    section, _ = show_drafts(page)
    select_note(section, "带图稿")
    section.get_by_role("button", name="清理所选").click()
    unlink = Path.unlink

    def locked(path, *args, **kwargs):
        if path == cover:
            raise PermissionError("locked")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", locked)
    with page.expect_response("**" + CLEANUP) as result, page.expect_response("**" + PREVIEW) as refreshed:
        page.get_by_role("dialog").get_by_role("button", name="确认清理").click()
    actual = result.value.json()
    assert actual["status"] == "partial" and actual["removed_count"] == actual["pending_asset_count"] == 1
    assert cover.exists() and agent.get(f"{TASKS}/{draft}").status == 404
    assert refreshed.value.json()["total_count"] == 0
    pw.expect(page.get_by_role("region", name="本地数据管理")).to_contain_text(actual["message"])


def test_long_titles_and_confirmation_fit_narrow_screens(settings_page, agent):
    page, pw, _ = settings_page
    title = "试验记录" + "ABC123" * 8
    import_note(agent, title)
    section, _ = show_drafts(page)
    select_note(section, title)
    dialog = page.get_by_role("dialog")
    for region in (section, dialog):
        if region is dialog:
            section.get_by_role("button", name="清理所选").click()
        pw.expect(region).to_contain_text(title)
        for width in (1360, 768, 721, 720, 481, 480, 375, 320):
            page.set_viewport_size({"width": width, "height": 900})
            assert page.evaluate("document.documentElement.scrollWidth") <= width
            assert region.evaluate("p => p.scrollWidth <= p.clientWidth")
            for button in region.get_by_role("button").all():
                box = button.bounding_box()
                assert box and box["height"] >= 44 and 0 <= box["x"] <= width - box["width"]
                assert button.evaluate("b => b.scrollWidth <= b.clientWidth")
