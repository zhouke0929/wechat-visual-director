"""Exercise preview and confirmed cleanup on an isolated, offline Workbench."""

import os
import re
import secrets
import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from test_backup_catalog import CATALOG as BACKUPS
from test_backup_catalog import isolated_app  # noqa: F401 - isolate the default app before importing main
from visual_director.data_recovery import DATASET_DATABASE
from visual_director.image_provider import ManualImageProvider
from visual_director.upgrade_data import backup_upgrade_data, capture_upgrade_data


@pytest.fixture
def settings_page(tmp_path, monkeypatch, isolated_app):
    required = os.environ.get("WVD_REQUIRE_PILOT_BROWSER") == "1"
    if required:
        from playwright import sync_api as pw
    else:
        pw = pytest.importorskip("playwright.sync_api")
    root = Path(__file__).resolve().parents[3]
    dist = Path(os.environ.get("VISUAL_DIRECTOR_WEB_DIST") or root / "apps/web/dist").resolve()
    if not (dist / "index.html").is_file():
        if required:
            pytest.fail("Build the workbench before running the browser acceptance")
        pytest.skip("Workbench build unavailable")

    monkeypatch.setenv("VISUAL_DIRECTOR_WEB_DIST", str(dist))
    app = isolated_app(str(tmp_path / "data" / DATASET_DATABASE), image_provider=ManualImageProvider())
    monkeypatch.setattr(app.state.software_update, "status", lambda: {"update": None})
    # On Windows port 0 can yield a browser-blocked port (e.g. 3659). Reserve a
    # high loopback port and pass the same socket to the server without a race.
    listener = socket.socket()
    for _ in range(32):
        try:
            listener.bind(("127.0.0.1", 49152 + secrets.randbelow(16384)))
            break
        except OSError:
            continue
    else:
        listener.close()
        pytest.fail("Cannot reserve a loopback port for the isolated settings test")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 12
        while not server.started:
            assert thread.is_alive() and time.monotonic() < deadline
            time.sleep(0.05)
        origin = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
        with pw.sync_playwright() as runner:
            try:
                browser = runner.chromium.launch(headless=True)
            except pw.Error as exc:
                if required:
                    raise
                pytest.skip(f"Chromium unavailable: {exc}")
            try:
                page = browser.new_page(base_url=origin, viewport={"width": 1360, "height": 900})
                page.set_default_timeout(5000)
                page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(origin + "/") else r.abort())
                reads = []
                page.on("request", lambda r: reads.append(r) if r.url.startswith(origin + BACKUPS) else None)
                page.goto("/settings", wait_until="networkidle")
                assert not reads
                yield page, pw, reads
            finally:
                browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        listener.close()
        app.state.repository.connection.close()


def make_backups(page, tmp_path, count=2):
    result = page.request.post("/api/v1/article-tasks", multipart={
        "markdown_file": {"name": "note.md", "mimeType": "text/markdown", "buffer": "# 备份样稿\n\n一篇小记。".encode()}
    })
    assert result.ok, result.text()
    # Repeat the upgrade on the same manuscript, not on a second import with a different task ID.
    baseline = dict(capture_upgrade_data(tmp_path), source_version="1.0.7")
    return [Path(backup_upgrade_data(baseline)["backup_root"]) for _ in range(count)]


PREVIEW = BACKUPS + "/preview"
CLEANUP = BACKUPS + "/cleanup"


def show_usage(page):
    panel = page.get_by_role("region", name="本地数据管理")
    with page.expect_response("**" + PREVIEW) as response:
        panel.get_by_role("button", name="查看占用").press("Enter")
    assert response.value.ok
    return panel, response.value.json()


def kept_backup(backups, preview):
    keepers = {item["duplicate_of"] for item in preview["items"] if item["duplicate_of"]}
    keeper, = [b for b in backups if "data--" + b.name in keepers]
    return keeper


def test_usage_is_on_demand_and_never_shows_paths(settings_page, tmp_path):
    page, pw, requests = settings_page
    panel, preview = show_usage(page)
    assert preview["items"] == []
    pw.expect(panel).to_contain_text("暂无备份")
    pw.expect(panel.get_by_role("button", name="清理重复备份")).to_have_count(0)

    backup, = make_backups(page, tmp_path, count=1)
    panel.get_by_role("button", name="重新统计").press("Enter")
    pw.expect(panel).to_contain_text("1 份备份")
    pw.expect(panel).to_contain_text("文章与素材")
    pw.expect(panel).to_contain_text(re.compile(r"\d+(?:\.\d+)? [KM]B"))
    pw.expect(panel).not_to_contain_text(backup.name)
    pw.expect(panel).not_to_contain_text(str(tmp_path))
    pw.expect(panel.get_by_role("button", name=re.compile("清理|删除|恢复|核验|复制路径"))).to_have_count(0)
    panel.get_by_role("button", name="收起").press("Enter")
    pw.expect(panel.get_by_role("button", name="查看占用")).to_have_attribute("aria-expanded", "false")
    assert len(requests) == 2
    assert all(r.method == "GET" and r.url.endswith(PREVIEW) for r in requests)
    assert all(r.headers.get("x-settings-intent") == "local-operator" for r in requests)
    assert (backup / DATASET_DATABASE).is_file()


def test_retry_only_reloads_usage_and_preserves_unsaved_settings(settings_page):
    page, pw, reads = settings_page
    page.get_by_role("button", name="完整交付").click()
    model = page.get_by_label("Model ID")
    app_id = page.get_by_label("AppID")
    model.fill("pending-model")
    app_id.fill("pending-account")
    requests = []
    page.on("request", lambda r: requests.append(r.url))
    page.route("**" + PREVIEW, lambda r: r.fulfill(status=503, json={"error": {"message": "暂时无法读取备份"}}),
               times=2)
    retry = page.get_by_role("button", name="重新加载本地数据")
    for button in (page.get_by_role("button", name="查看占用"), retry):
        with page.expect_response("**" + PREVIEW) as result:
            button.press("Enter")
        assert result.value.status == 503
        pw.expect(retry).to_be_enabled()
        pw.expect(model).to_have_value("pending-model")
        pw.expect(app_id).to_have_value("pending-account")
    retry.press("Enter")
    pw.expect(page.get_by_text("暂无备份")).to_be_visible()
    pw.expect(model).to_have_value("pending-model")
    pw.expect(app_id).to_have_value("pending-account")
    assert len(reads) == 3
    unfinished = [url for url in requests if url.endswith("/api/v1/settings/unfinished/preview")]
    assert len(unfinished) == 1  # Opening loads both; a backup retry only reloads backups.
    assert [url for url in requests if url not in unfinished] == [r.url for r in reads]


def test_duplicate_cleanup_cancel_then_confirm_once(settings_page, tmp_path):
    page, pw, requests = settings_page
    backups = make_backups(page, tmp_path)
    panel, preview = show_usage(page)
    assert preview["duplicate_count"] == 1
    keeper = kept_backup(backups, preview)
    before = (keeper / DATASET_DATABASE).read_bytes()
    pw.expect(panel).to_contain_text("预计可释放")
    cleanup = panel.get_by_role("button", name="清理重复备份")
    dialog = page.get_by_role("dialog")
    cancel = dialog.get_by_role("button", name="取消")
    for key in ("Escape", "Enter"):
        cleanup.press("Enter")
        pw.expect(dialog).to_contain_text("1 份重复备份")
        pw.expect(dialog).to_contain_text("保留")
        pw.expect(cancel).to_be_focused()
        page.keyboard.press(key)
        pw.expect(dialog).to_be_hidden()
        pw.expect(cleanup).to_be_focused()
        assert len(requests) == 1 and all(b.is_dir() for b in backups)

    held = []
    page.route("**" + CLEANUP, lambda route: held.append(route), times=1)
    cleanup.press("Enter")
    with page.expect_request("**" + CLEANUP) as sending:
        dialog.get_by_role("button", name="确认清理").press("Enter")
    assert sending.value.headers.get("x-settings-intent") == "local-operator"
    assert sending.value.post_data_json == {"preview_token": preview["cleanup_token"], "confirm": True}
    pw.expect(cancel).to_be_disabled()
    pw.expect(dialog.get_by_role("button", name="正在清理")).to_be_disabled()
    page.keyboard.press("Escape")
    page.keyboard.press("Enter")
    pw.expect(dialog).to_be_visible()
    with page.expect_response("**" + PREVIEW) as refresh:
        held[0].continue_()
    assert refresh.value.json()["duplicate_count"] == 0
    pw.expect(dialog).to_be_hidden()
    pw.expect(panel).to_contain_text("已清理 1 份重复备份")
    pw.expect(panel).to_contain_text("1 份备份")
    pw.expect(cleanup).to_have_count(0)
    assert [r.method for r in requests] == ["GET", "POST", "GET"]
    assert [b for b in backups if b.exists()] == [keeper]
    assert (keeper / DATASET_DATABASE).read_bytes() == before


def test_changed_keeper_invalidates_confirmation_and_refreshes_preview(settings_page, tmp_path):
    page, pw, requests = settings_page
    backups = make_backups(page, tmp_path)
    panel, preview = show_usage(page)
    panel.get_by_role("button", name="清理重复备份").click()
    keeper = kept_backup(backups, preview)
    (keeper / DATASET_DATABASE).write_bytes(b"damaged")
    with page.expect_response("**" + CLEANUP) as result, page.expect_response("**" + PREVIEW) as refresh:
        page.get_by_role("dialog").get_by_role("button", name="确认清理").click()
    assert result.value.status == 409
    assert refresh.value.json()["duplicate_count"] == 0
    pw.expect(panel).to_contain_text(result.value.json()["error"]["message"])
    pw.expect(panel.get_by_role("button", name="清理重复备份")).to_have_count(0)
    assert [r.method for r in requests] == ["GET", "POST", "GET"]
    assert all(b.is_dir() for b in backups)


def test_unknown_cleanup_result_retries_preview_only(settings_page, tmp_path):
    page, pw, requests = settings_page
    make_backups(page, tmp_path)
    panel, _ = show_usage(page)
    panel.get_by_role("button", name="清理重复备份").click()
    page.route("**" + CLEANUP, lambda r: r.abort(), times=1)
    page.route("**" + PREVIEW, lambda r: r.fulfill(status=503, json={"error": {"message": "读取失败"}}), times=1)
    page.get_by_role("dialog").get_by_role("button", name="确认清理").click()
    retry = panel.get_by_role("button", name="重新加载本地数据")
    pw.expect(retry).to_be_enabled()
    pw.expect(panel).to_contain_text("未能确认清理结果")
    pw.expect(panel.get_by_role("button", name="清理重复备份")).to_have_count(0)
    retry.click()
    pw.expect(panel.get_by_role("button", name="清理重复备份")).to_be_enabled()
    pw.expect(page.get_by_role("dialog")).to_be_hidden()
    assert [r.method for r in requests] == ["GET", "POST", "GET", "GET"]


def test_partial_cleanup_reports_actual_progress_then_requires_fresh_consent(settings_page, tmp_path, monkeypatch):
    from visual_director import backup_cleanup

    page, pw, requests = settings_page
    backups = make_backups(page, tmp_path, count=3)
    panel, preview = show_usage(page)
    assert preview["duplicate_count"] == 2
    keeper = kept_backup(backups, preview)
    remove = backup_cleanup._remove_copy
    calls = 0

    def fail_second(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise PermissionError("in use")
        return remove(*args, **kwargs)

    monkeypatch.setattr(backup_cleanup, "_remove_copy", fail_second)
    cleanup = panel.get_by_role("button", name="清理重复备份")
    confirm = page.get_by_role("dialog").get_by_role("button", name="确认清理")
    cleanup.click()
    with page.expect_response("**" + CLEANUP) as result, page.expect_response("**" + PREVIEW) as refresh:
        confirm.click()
    progress, updated = result.value.json(), refresh.value.json()
    assert progress["status"] == "partial" and progress["removed_count"] == updated["duplicate_count"] == 1
    assert progress["removed_bytes"] == preview["reclaimable_bytes"] - updated["reclaimable_bytes"] > 0
    assert preview["cleanup_token"] != updated["cleanup_token"]
    removed_kb = round(progress["removed_bytes"] / 1024, 1)
    pw.expect(panel).to_contain_text(f"已清理 1 份重复备份，共 {removed_kb:g} KB")
    pw.expect(panel).to_contain_text(progress["message"])
    pw.expect(cleanup).to_be_enabled()
    assert sum(b.exists() for b in backups) == 2
    assert [r.method for r in requests] == ["GET", "POST", "GET"]
    cleanup.click()
    with page.expect_response("**" + PREVIEW) as final:
        confirm.click()
    assert final.value.json()["duplicate_count"] == 0
    assert [r.method for r in requests] == ["GET", "POST", "GET", "POST", "GET"]
    assert requests[3].post_data_json == {"preview_token": updated["cleanup_token"], "confirm": True}
    assert [b for b in backups if b.exists()] == [keeper]


def test_usage_and_confirmation_fit_desktop_and_mobile(settings_page, tmp_path):
    page, pw, _ = settings_page
    make_backups(page, tmp_path)
    panel, _ = show_usage(page)
    dialog = page.get_by_role("dialog")
    cleanup = panel.get_by_role("button", name="清理重复备份")
    pw.expect(cleanup).to_be_enabled()
    for region in (panel, dialog):
        if region is dialog:
            cleanup.click()
            pw.expect(dialog).to_be_visible()
        for width in (1360, 768, 721, 720, 481, 480, 375, 320):
            page.set_viewport_size({"width": width, "height": 900})
            assert page.evaluate("document.documentElement.scrollWidth") <= width
            assert region.evaluate("p => p.scrollWidth <= p.clientWidth")
            for button in region.get_by_role("button").all():
                box = button.bounding_box()
                assert box and box["height"] >= 44 and 0 <= box["x"] <= width - box["width"]
                assert button.evaluate("b => b.scrollWidth <= b.clientWidth")


def test_incomplete_stats_disable_cleanup_even_with_other_duplicates(settings_page, tmp_path):
    page, pw, _ = settings_page
    backups = make_backups(page, tmp_path, count=3)
    # This copy cannot be counted without following a link.
    os.link(backups[0] / DATASET_DATABASE, tmp_path / "second-link")
    panel, preview = show_usage(page)
    assert preview["partial"] and preview["total_bytes"] is None
    pw.expect(panel).to_contain_text("大小未知")
    pw.expect(panel).not_to_contain_text(re.compile(r"\b0 B\b"))
    pw.expect(panel.get_by_role("button", name="清理重复备份")).to_have_count(0)
