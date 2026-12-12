"""Browser regression for an explicitly isolated, empty source/test workbench.

Requires Python Playwright and local Edge (or --channel chromium). No real state
is written; task management uses intercepted fake responses.
Never run against the user's formal installation: runtime identity is checked.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright


MODES = ["已有文章", "有一个选题", "创作新主题"]
INK = "rgb(19, 32, 31)"
TEAL = "rgb(15, 118, 110)"


def geometry(page) -> dict:
    return page.evaluate("""() => ({
        page: [innerWidth, innerHeight, document.documentElement.scrollWidth,
               document.documentElement.scrollHeight, scrollY],
        boxes: ['.home-page h1', '.brief-paper', '.brief-copy'].map(selector => {
            const r = document.querySelector(selector).getBoundingClientRect();
            return [r.x, r.y, r.width, r.height];
        })
    })""")


def check_buttons(page, *, returning=False, copied=False):
    # Keep hover out of the comparison, including immediately after a click.
    page.mouse.move(0, 0)
    copy = page.locator(".brief-copy")
    expect(copy).to_have_css("background-color", TEAL if copied else INK)
    if copied:
        expect(copy).to_have_attribute("data-copy-state", "copied")
    expect(copy).to_have_css("color", "rgb(255, 255, 255)")
    if returning:
        link = page.locator(".recent-story .open-story")
        expect(link).to_have_css("background-color", TEAL)
        expect(link).to_have_css("color", "rgb(255, 255, 255)")


def check_first_visit(page):
    expect(page.locator("main.home-page .first-story")).to_be_visible()
    expect(page.locator(".first-story h1")).to_contain_text("让 Agent 排版")
    expect(page.locator(".recent-story, .install-entry")).to_have_count(0)
    expect(page.get_by_text("还没安装？")).to_have_count(0)
    expect(page.locator(".brief-choices button")).to_have_text(MODES)
    expect(page.locator('.brief-choices [aria-pressed="true"]')).to_have_text(MODES[0])
    expect(page.locator(".brief-copy")).to_have_text("复制给 Agent 的指令")
    check_buttons(page)


def check_layout(page):
    for width, height in [
        (320, 640), (355, 700), (375, 812), (390, 844), (640, 820), (768, 1024),
        (940, 900), (941, 900), (1280, 720), (1366, 768), (1440, 900), (1920, 1080),
    ]:
        page.set_viewport_size({"width": width, "height": height})
        for mode in MODES:
            page.get_by_role("button", name=mode, exact=True).click()
            expect(page.locator('.brief-choices [aria-pressed="true"]')).to_have_text(mode)
            frame = geometry(page)
            assert frame["page"][2] == width, (mode, frame)
            assert page.locator("#agent-writing-prompt").evaluate(
                "el => el.scrollHeight <= el.clientHeight + 1 && el.scrollWidth <= el.clientWidth + 1"
            ), (mode, frame)
            if width >= 1280:
                assert frame["page"][3] == height, (mode, frame)
                assert all(y >= 0 and y + h <= height for _, y, _, h in frame["boxes"]), (mode, frame)
    page.set_viewport_size({"width": 1366, "height": 768})
    page.get_by_role("button", name=MODES[0], exact=True).click()
    page.mouse.move(0, 0)


def fake_task(i, *, frozen=False):
    return {
        "id": f"ui-{i}", "title": f"界面测试文章 {i}", "article_type": "viewpoint_trend",
        "history_window": 5, "updated_at": f"2026-09-{21 - i:02}T00:00:00Z",
        "status": "publication_frozen" if frozen else "plan_selected",
        "selected_plan_id": f"plan-{i}", "active_publication_revision_id": f"rev-{i}" if frozen else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--channel", default="msedge")
    args = parser.parse_args()
    parsed = urlsplit(args.url)
    assert parsed.scheme == "http" and parsed.hostname == "127.0.0.1"
    with urlopen(f"{args.url}/health") as response:
        identity = json.load(response)["runtime_identity"]
    assert identity["mode"] != "installed" and identity["install_root"] is None
    assert Path(identity["data_root"]).resolve() == args.data_root.resolve()
    assert identity["task_count"] == 0
    args.output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, channel=args.channel)
        context = browser.new_context(viewport={"width": 1366, "height": 768})
        errors: list[str] = []
        tasks: list[dict] = []
        deleted: list[str] = []
        reads: list[tuple[int, int]] = []

        def fake_api(route):
            request = route.request
            url = urlsplit(request.url)
            if url.path.endswith("/settings/software-update"):
                route.fulfill(json={"update": None})
            elif url.path.endswith("/article-tasks/batch-delete") and request.method == "POST":
                ids = request.post_data_json["task_ids"]
                deleted.extend(ids)
                tasks[:] = [task for task in tasks if task["id"] not in ids]
                route.fulfill(json={
                    "deleted_count": len(ids), "deleted_task_ids": ids,
                    "missing_task_ids": [], "asset_cleanup_warnings": [],
                })
            elif url.path.endswith("/article-tasks") and request.method == "GET":
                query = parse_qs(url.query)
                number, size = int(query["page"][0]), int(query["page_size"][0])
                reads.append((number, size))
                pages = max(1, (len(tasks) + size - 1) // size)
                route.fulfill(json={
                    "schema_version": "article_task_page.v0.1",
                    "items": tasks[(number - 1) * size:number * size],
                    "total": len(tasks), "page": number, "page_size": size, "total_pages": pages,
                    "has_previous": number > 1, "has_next": number < pages,
                })
            else:
                if request.method != "GET" or "/settings/onboarding" in url.path:
                    errors.append(f"Unexpected request: {request.method} {url.path}")
                route.fulfill(status=404, json={"error": {"message": "测试任务不存在"}})

        def new_page(ctx):
            tab = ctx.new_page()
            tab.on("pageerror", lambda error: errors.append(str(error)))
            tab.route("**/api/v1/**", fake_api)
            # Never access the user's clipboard, including after a reload.
            tab.add_init_script("""Object.defineProperty(navigator, "clipboard", {
                value: { writeText: async text => { window.copiedPrompt = text; } }
            })""")
            return tab

        page = new_page(context)
        page.goto(args.url, wait_until="networkidle")
        check_first_visit(page)
        guide = page.get_by_role("list", name="从发稿到交付")
        expect(guide).to_be_visible()
        expect(guide.get_by_role("button")).to_have_count(0)
        expect(page.get_by_role("link", name="上手指南")).to_have_count(0)
        expect(page.locator('input[type="file"], form, .task-list')).to_have_count(0)
        expect(page.get_by_role("link", name="最近任务", exact=True)).to_have_attribute("href", "/tasks")
        expect(page.get_by_role("link", name="主题样本册")).to_have_attribute("href", "/theme-gallery")
        check_layout(page)
        page.screenshot(path=str(args.output / "desktop.png"), full_page=True)
        before = geometry(page)
        prompt = page.locator("#agent-writing-prompt")
        copy = page.locator(".brief-copy")
        expect(prompt).to_have_js_property("readOnly", True)
        for mode, keywords in zip(MODES, [("原文", "原图"), ("【填写选题】", "初稿"), ("新主题", "组件")]):
            page.get_by_role("button", name=mode, exact=True).click()
            expect(copy).to_have_attribute("data-copy-state", "idle")
            expect(guide).to_contain_text("发送选题" if mode == "有一个选题" else "发送原文")
            instruction = prompt.input_value()
            assert all(word in instruction for word in (*keywords, "wechat-visual-director"))
            assert geometry(page) == before
            copy.click()
            expect(copy).to_have_attribute("data-copy-state", "copied")
            expect(copy).to_have_text("已复制")
            assert page.evaluate("window.copiedPrompt") == prompt.input_value()
            check_buttons(page, copied=True)
            assert geometry(page) == before
            if mode == MODES[0]:
                expect(copy).to_have_attribute("data-copy-state", "idle", timeout=3000)
                check_buttons(page)
                assert geometry(page) == before
        page.evaluate("() => { navigator.clipboard.writeText = async () => { throw new Error('denied'); }; }")
        copy.click()
        expect(copy).to_have_attribute("data-copy-state", "failed")
        expect(page.get_by_role("status").filter(has_text="请手动复制")).to_be_visible()
        expect(prompt).to_be_focused()
        assert prompt.evaluate("el => el.selectionStart === 0 && el.selectionEnd === el.value.length")
        check_buttons(page)
        assert geometry(page) == before
        # An outstanding copy must not restore stale success after switching modes.
        page.evaluate("""() => {
            navigator.clipboard.writeText = () => new Promise(resolve => { window.finishCopy = resolve; });
        }""")
        copy.click()
        expect(copy).to_have_attribute("data-copy-state", "copying")
        expect(copy).to_be_disabled()
        page.get_by_role("button", name="有一个选题").click()
        page.evaluate("window.finishCopy()")
        expect(copy).to_have_attribute("data-copy-state", "idle")
        assert geometry(page) == before
        assert reads == [(1, 4)], reads

        # Guidance is static: no persistence request or confirmation is required.
        page.reload(wait_until="networkidle")
        check_first_visit(page)
        assert geometry(page) == before

        page.get_by_role("link", name="最近任务", exact=True).click()
        expect(page).to_have_url(f"{args.url}/tasks")
        expect(page.get_by_role("heading", name="还没有视觉任务")).to_be_visible()
        page.reload(wait_until="networkidle")
        expect(page.get_by_role("heading", name="最近任务", exact=True)).to_be_visible()
        expect(page.get_by_role("link", name="视觉主编首页", exact=True)).to_have_attribute("href", "/")
        expect(page.locator('header nav [aria-current="page"]')).to_have_text("最近任务")
        page.get_by_role("link", name="回到首页开始").click()
        check_first_visit(page)

        # Simulate a handoff while the author is preparing a different instruction.
        tasks.append(fake_task(1, frozen=True))
        page.get_by_role("button", name="创作新主题").click()
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        lead = page.locator(".recent-story .open-story")
        items = page.locator(".recent-story .index-item")
        expect(lead).to_have_text("查看定稿")
        expect(lead).to_have_attribute("href", "/tasks/ui-1")
        expect(items).to_have_count(0)
        expect(page.locator(".recent-index")).to_have_count(0)
        expect(page.locator('.brief-choices [aria-pressed="true"]')).to_have_text("创作新主题")
        check_buttons(page, returning=True)

        # Keep the current list and the composer available during a failed refresh.
        tasks.extend(fake_task(i) for i in range(2, 11))
        page.route("**/api/v1/article-tasks?*", lambda r: r.fulfill(status=503, body="unavailable"), times=1)
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        alert = page.get_by_role("alert")
        expect(alert).to_be_visible()
        expect(lead).to_have_text("查看定稿")
        expect(copy).to_be_enabled()
        alert.get_by_role("button", name="重试").click()
        expect(alert).to_have_count(0)
        expect(lead).to_have_text("继续编辑")
        expect(lead).to_have_attribute("href", "/tasks/ui-2")
        expect(page.locator(".recent-story h1")).to_have_text(tasks[1]["title"])
        expect(items).to_have_count(3)
        assert items.evaluate_all("links => links.map(a => a.pathname)") == [
            "/tasks/ui-1", "/tasks/ui-3", "/tasks/ui-4"
        ]
        check_layout(page)
        check_buttons(page, returning=True)
        page.screenshot(path=str(args.output / "returning.png"), full_page=True)
        copy.click()
        expect(copy).to_have_text("已复制")
        assert page.evaluate("window.copiedPrompt") == prompt.input_value()
        check_buttons(page, returning=True, copied=True)
        expect(copy).to_have_attribute("data-copy-state", "idle", timeout=3000)
        check_buttons(page, returning=True)

        # Exercise existing pagination/selection/deletion with fake tasks only.
        page.get_by_role("link", name="查看全部").click()
        expect(page.locator(".task-row")).to_have_count(8)
        page.get_by_role("button", name="下一页").click()
        expect(page.locator(".task-row")).to_have_count(2)
        expect(page.locator(".task-index").first).to_have_text("09")
        page.get_by_role("button", name="管理历史任务").click()
        page.get_by_role("button", name="全选本页").click()
        page.get_by_role("button", name="删除所选").click()
        expect(page.get_by_role("dialog")).to_be_visible()
        page.get_by_role("button", name="保留任务").click()
        assert not deleted
        page.get_by_role("button", name="删除所选").click()
        page.get_by_role("button", name="确认永久删除").click()
        expect(page.locator(".task-row")).to_have_count(8)
        expect(page.get_by_role("navigation", name="历史任务分页")).to_contain_text("第 1 / 1 页")
        assert deleted == ["ui-9", "ui-10"]
        page.screenshot(path=str(args.output / "tasks.png"), full_page=True)
        page.locator(".task-row").first.click()
        page.get_by_role("link", name="返回最近任务").click()
        expect(page).to_have_url(f"{args.url}/tasks")
        expect(page.locator(".task-row")).to_have_count(8)
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.get_by_role("link", name="视觉主编首页", exact=True).click()
        expect(lead).to_have_attribute("href", "/tasks/ui-2")
        assert page.evaluate("scrollY") == 0
        page.get_by_role("link", name="最近任务", exact=True).click()
        page.get_by_role("button", name="管理历史任务").click()
        page.get_by_role("button", name="全选本页").click()
        page.get_by_role("button", name="删除所选").click()
        page.get_by_role("button", name="确认永久删除").click()
        expect(page.get_by_role("heading", name="还没有视觉任务")).to_be_visible()
        assert not tasks and len(deleted) == 10
        page.get_by_role("link", name="回到首页开始").click()
        check_first_visit(page)
        assert geometry(page) == before

        # A new browser context shows the same guide without an acknowledgement.
        mobile = browser.new_context(viewport={"width": 390, "height": 844})
        phone = new_page(mobile)
        phone.goto(args.url, wait_until="networkidle")
        check_first_visit(phone)
        assert phone.evaluate("document.documentElement.scrollWidth <= innerWidth")
        phone.screenshot(path=str(args.output / "mobile.png"), full_page=True)
        phone.get_by_role("link", name="最近任务", exact=True).click()
        expect(phone.get_by_role("heading", name="还没有视觉任务")).to_be_visible()
        assert phone.evaluate("document.documentElement.scrollWidth <= innerWidth")
        phone.route("**/api/v1/article-tasks?*", lambda r: r.fulfill(status=503, body="unavailable"), times=1)
        phone.goto(args.url, wait_until="networkidle")
        expect(phone.get_by_role("alert")).to_be_visible()
        expect(phone.locator(".brief-copy")).to_be_enabled()
        phone.get_by_role("button", name="重试").click()
        expect(phone.get_by_role("alert")).to_have_count(0)
        check_first_visit(phone)
        assert not errors, errors
        assert context.request.get(f"{args.url}/health").json()["runtime_identity"]["task_count"] == 0
        browser.close()
    print("PASS: first and returning home, three modes, stable copy and button colors, "
          "retry, pagination/deletion, empty history, 320-1920px, no real task writes")


if __name__ == "__main__":
    main()
