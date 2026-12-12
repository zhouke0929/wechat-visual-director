"""A second client hands work to an already-open history list."""

import httpx
import pytest

from host_fixture import submit_fixture
from test_inline_blur_browser import blur_task, live_page  # noqa: F401 - temporary DB and Chromium
from visual_director.software_update import SoftwareUpdate


TASKS = "/api/v1/article-tasks"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(SoftwareUpdate, "status", lambda self: {"update": None})


@pytest.fixture
def history(blur_task, live_page):
    base = blur_task[0]
    page, pw = live_page
    page.goto(base + "/tasks", wait_until="networkidle")
    pw.expect(page.get_by_role("navigation", name="历史任务分页")).to_contain_text("共 1 篇")
    with httpx.Client(base_url=base, trust_env=False) as agent:
        yield page, pw, agent


def import_article(agent, title, *, ready=True):
    markdown = f"# {title}\n\n窗台上摆着一盆绿萝。"
    result = agent.post(TASKS, files={"markdown_file": ("window.md", markdown.encode(), "text/markdown")})
    result.raise_for_status()
    task = result.json()["task"]
    if ready:
        submit_fixture(agent, f'{TASKS}/{task["id"]}', task["version"]).raise_for_status()
    return task["id"]


def return_to_window(page):
    # Headless Chromium keeps background tabs visible. Replay one browser return burst.
    page.evaluate("""() => {
        document.dispatchEvent(new Event("visibilitychange"));
        window.dispatchEvent(new Event("focus"));
        window.dispatchEvent(new PageTransitionEvent("pageshow", {persisted:true}));
    }""")


def test_return_lists_the_new_delivery_once_and_omits_unfinished_articles(history):
    page, pw, agent = history
    requests = []
    page.on("request", lambda r: requests.append(r.url) if TASKS + "?" in r.url else None)
    import_article(agent, "仍在整理", ready=False)
    import_article(agent, "交来的第二篇")
    pw.expect(page.locator(".task-row")).to_have_count(1)
    assert not requests
    return_to_window(page)
    pw.expect(page.get_by_role("heading", name="交来的第二篇")).to_be_visible()
    pw.expect(page.get_by_role("heading", name="仍在整理")).to_have_count(0)
    pw.expect(page.locator(".task-row")).to_have_count(2)
    assert len(requests) == 1


def test_late_return_response_cannot_replace_a_new_search_or_move_a_selection(history):
    page, pw, agent = history
    import_article(agent, "窗台笔记")
    search = page.get_by_role("searchbox", name="按文章标题查找")

    def delay_return():
        held = []
        page.route(f"**{TASKS}?*", lambda route: held.append(route), times=1)
        with page.expect_request(f"**{TASKS}?*", timeout=3000):
            return_to_window(page)
        return held

    def release(held):
        route, = held
        with page.expect_response(route.request.url) as finished:
            route.continue_()
        assert finished.value.ok
        finished.value.finished()
        page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")

    old_list = delay_return()
    search.fill("窗台")
    search.press("Enter")
    pw.expect(page.get_by_role("heading", name="窗台笔记")).to_be_visible()
    release(old_list)
    pw.expect(page.locator(".task-row")).to_have_count(1)

    import_article(agent, "窗台新稿")
    old_search = delay_return()
    page.get_by_role("button", name="管理历史任务").click()
    page.get_by_role("checkbox", name="窗台笔记").click()
    release(old_search)
    pw.expect(page.get_by_role("checkbox")).to_have_count(1)
    pw.expect(page.get_by_role("checkbox", name="窗台笔记")).to_be_checked()


def test_back_and_recent_tasks_restore_search_page_scroll_and_clamp_a_removed_page(history):
    page, pw, agent = history
    ids = [import_article(agent, f"窗台笔记 {n:02}") for n in range(14)]
    page.set_viewport_size({"width": 1180, "height": 420})
    search = page.get_by_role("searchbox", name="按文章标题查找")
    pagination = page.get_by_role("navigation", name="历史任务分页")
    search.fill("窗台笔记")
    search.press("Enter")
    page.get_by_role("button", name="下一页").click()
    pw.expect(pagination).to_contain_text("共 14 篇 · 第 2 / 2 页")
    # The input can already contain the next search, independent of the applied filter.
    search.fill("尚未查找")
    page.evaluate("history.replaceState({other: 'preserved'}, '')")
    for back in (True, False):
        row = page.locator(".task-row").nth(4)
        y = row.evaluate("e => { e.scrollIntoView({block: 'center'}); return scrollY; }")
        assert y > 100
        row.click()
        recent = page.get_by_role("link", name="最近任务")
        pw.expect(recent).to_be_visible()
        if back:
            # A same-document popstate does not produce a new document load.
            page.go_back(wait_until="commit", timeout=5000)
            page.wait_for_url("**/tasks", wait_until="commit", timeout=5000)
            assert page.evaluate("history.state.other") == "preserved"
        else:
            page.reload(wait_until="networkidle")
            recent.click()
        pw.expect(pagination).to_contain_text("共 14 篇 · 第 2 / 2 页")
        pw.expect(search).to_have_value("尚未查找")
        page.wait_for_function("y => Math.abs(scrollY - y) <= 2", arg=y, timeout=3000)
    agent.post(TASKS + "/batch-delete", json={"task_ids": ids[:6]}).raise_for_status()
    return_to_window(page)
    pw.expect(pagination).to_contain_text("共 8 篇 · 第 1 / 1 页")
    pw.expect(page.locator(".task-row")).to_have_count(8)
    pw.expect(search).to_have_value("尚未查找")

    # A new list opened from the homepage is not a return from this article.
    page.get_by_role("link", name="视觉主编首页").click()
    page.get_by_role("navigation", name="工作台导航").get_by_role("link", name="最近任务").click()
    pw.expect(pagination).to_contain_text("共 9 篇 · 第 1 / 2 页")
    pw.expect(search).to_have_value("")
