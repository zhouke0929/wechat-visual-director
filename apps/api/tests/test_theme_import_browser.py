"""Real file input, gallery and local HTTP writes; no installed user data."""
import json

from test_backup_catalog import isolated_app  # noqa: F401
from test_settings_backups_browser import settings_page  # noqa: F401
from test_theme_review import manifest


def _upload(page, pack):
    page.get_by_role("button", name="导入主题扩展包", exact=True).wait_for()
    with page.expect_response("**/theme-packs/install") as response:
        page.locator("input[type=file]").set_input_files({
            "name": "sample.json", "mimeType": "application/json", "buffer": json.dumps(pack).encode(),
        })
    return response.value.status


def _open(page):
    page.set_default_timeout(20000)
    page.goto("/theme-gallery?collection=custom", wait_until="networkidle")


def test_conflict_copy_replace_restore_and_stale_delete(settings_page):
    page, pw, _ = settings_page
    _open(page)
    pack = dict(manifest(), id="import_probe")
    assert _upload(page, pack) == 200
    pw.expect(page.locator("article")).to_have_count(1)
    assert _upload(page, pack) == 200
    page.get_by_text("没有重复导入", exact=False).wait_for()
    pack["design_system"]["layouts"]["heading"]["gap"] = 7
    dialog = page.get_by_role("dialog")
    assert _upload(page, pack) == 409
    pw.expect(dialog).to_contain_text("不同之处：组件布局。")
    for width in (1360, 561, 560, 375, 320):
        page.set_viewport_size({"width": width, "height": 812})
        assert dialog.evaluate("d => d.scrollWidth <= d.clientWidth && d.getBoundingClientRect().right <= innerWidth")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.keyboard.press("Escape")
    pw.expect(page.get_by_role("button", name="导入主题扩展包")).to_be_focused()
    pw.expect(page.locator("article")).to_have_count(1)
    for _ in range(2):
        assert _upload(page, pack) == 409
        dialog.get_by_role("button", name="另存为新主题").press("Enter")
        dialog.wait_for(state="hidden")
        pw.expect(page.locator("article")).to_have_count(2)
    origin = page.url.split("/theme-gallery")[0]
    stale = page.context.browser.new_page(base_url=origin)
    stale.route("**/*", lambda r: r.continue_() if r.request.url.startswith(origin + "/") else r.abort())
    _open(stale)
    assert _upload(page, pack) == 409
    dialog.get_by_role("button", name="替换本机版本").click()
    page.get_by_text("撤销替换", exact=True).wait_for()
    stale.on("dialog", lambda prompt: prompt.accept())
    with stale.expect_response(lambda r: r.request.method == "DELETE") as deletion:
        stale.get_by_role("button", name="删除", exact=True).first.click()
    assert deletion.value.status == 409
    stale.get_by_role("alert").wait_for()
    stale.get_by_text("撤销替换", exact=True).wait_for()
    stale.close()
    page.reload(wait_until="networkidle")
    undo = page.get_by_role("button", name="撤销替换")
    undo.press("Enter")
    dialog.get_by_role("button", name="取消").click()
    pw.expect(undo).to_be_focused()
    undo.click()
    dialog.get_by_role("button", name="恢复上一版").click()
    page.get_by_text("已恢复到上一版", exact=False).wait_for()
    pw.expect(undo).to_have_count(0)
    assert _upload(page, pack) == 409
    dialog.get_by_role("button", name="取消").click()
    pw.expect(page.locator("article")).to_have_count(2)


def test_install_reports_sample_not_design_approval(settings_page):
    page, pw, _ = settings_page
    _open(page)
    page.set_viewport_size({"width": 375, "height": 812})
    pack = dict(manifest(), id="only_changed_id")
    assert _upload(page, pack) == 200
    card = page.locator("article")
    pw.expect(card).to_contain_text("全部布局与示例相同")
    pw.expect(card).to_contain_text("本机可用")
    page.get_by_role("status").get_by_role("link", name="查看样张 →").click()
    page.locator("[data-gallery-production-article]").wait_for()
    pw.expect(page.locator("main.workspace-page")).to_contain_text("全部布局与示例相同")
    pw.expect(page.locator("#theme-delivery")).to_contain_text("微信保存后的实际效果尚待核对")
    pw.expect(page.locator("main.workspace-page")).not_to_contain_text("通过微信实测")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_role("link", name="继续浏览其他主题 →").click()
    pw.expect(page.locator("article")).to_have_count(1)
    card.get_by_role("link", name="查看", exact=False).click()
    page.get_by_role("link", name="查看检查信息").click()
    page.get_by_role("link", name="主题样本册", exact=True).click()
    pw.expect(page.get_by_role("button", name="我的主题")).to_have_attribute("aria-pressed", "true")
    pw.expect(page.locator("article")).to_have_count(1)
    for label, expected in (("局部布局", "20 项沿用基础布局"), ("沿用布局", "沿用基础主题布局")):
        sample = dict(pack, name=label, id="part_sample" if label == "局部布局" else "base_sample")
        if label == "局部布局":
            design = pack["design_system"]
            sample["design_system"] = {**design, "layouts": {"hero": design["layouts"]["hero"]}}
        else:
            sample.pop("design_system")
        assert _upload(page, sample) == 200
        card = page.locator("article").filter(has_text=label)
        pw.expect(card).to_contain_text(expected)
        pw.expect(card).not_to_contain_text("未完成")
