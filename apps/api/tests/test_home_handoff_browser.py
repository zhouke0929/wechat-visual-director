"""Exercise the homepage against real deliveries in a temporary Workbench."""

import httpx
import pytest

from test_history_return_browser import TASKS, import_article, offline, return_to_window  # noqa: F401
from test_inline_blur_browser import blur_task, live_page  # noqa: F401 - isolated DB and Chromium
from test_inline_integrity_browser import paragraph


@pytest.fixture
def agent(blur_task):
    with httpx.Client(base_url=blur_task[0], trust_env=False) as client:
        yield client


def remove(agent, task_id):
    agent.post(TASKS + "/batch-delete", json={"task_ids": [task_id]}).raise_for_status()


def test_first_visit_receives_a_delivery_and_one_back_returns_from_the_loaded_editor(
    blur_task, live_page, agent
):
    base, seed, _ = blur_task
    page, pw = live_page
    remove(agent, seed.rsplit("/", 1)[-1])
    import_article(agent, "还没交稿", ready=False)
    page.goto(base + "/", wait_until="networkidle")
    pw.expect(page.locator(".first-story")).to_be_visible()
    pw.expect(page.get_by_role("button", name="已有文章")).to_have_attribute("aria-pressed", "true")
    topic = page.get_by_role("button", name="有一个选题")
    topic.click()
    prompt = page.locator("#agent-writing-prompt")
    chosen = prompt.input_value()

    task_id = import_article(agent, "窗台笔记")
    return_to_window(page)
    recent = page.locator(".recent-story")
    pw.expect(recent.get_by_role("heading", name="窗台笔记")).to_be_visible()
    pw.expect(recent.locator(".index-item")).to_have_count(0)
    pw.expect(topic).to_have_attribute("aria-pressed", "true")
    pw.expect(prompt).to_have_value(chosen)
    recent.get_by_role("link", name="继续编辑").click()
    pw.expect(page).to_have_url(f"{base}/tasks/{task_id}")
    page.get_by_role("tab", name="内容校对", exact=True).click()
    # The preview iframe can add its own history entry after the editor shell appears.
    pw.expect(paragraph(page)).to_have_text("窗台上摆着一盆绿萝。")
    page.wait_for_load_state("networkidle")
    page.go_back(wait_until="commit", timeout=5000)
    pw.expect(page).to_have_url(base + "/")
    pw.expect(recent.get_by_role("heading", name="窗台笔记")).to_be_visible()


def test_removing_recent_work_promotes_the_next_article_then_restores_first_visit(
    blur_task, live_page, agent
):
    base, seed, _ = blur_task
    page, pw = live_page
    seed_id = seed.rsplit("/", 1)[-1]
    new_id = import_article(agent, "新交来的第二篇")
    page.goto(base + "/", wait_until="networkidle")
    lead = page.locator(".open-story")
    others = page.locator(".index-item")
    pw.expect(lead).to_have_attribute("href", f"/tasks/{new_id}")
    pw.expect(others).to_have_attribute("href", f"/tasks/{seed_id}")
    theme = page.get_by_role("button", name="创作新主题")
    theme.click()
    prompt = page.locator("#agent-writing-prompt")
    chosen = prompt.input_value()

    remove(agent, new_id)
    return_to_window(page)
    pw.expect(lead).to_have_attribute("href", f"/tasks/{seed_id}")
    pw.expect(others).to_have_count(0)
    remove(agent, seed_id)
    return_to_window(page)
    pw.expect(page.locator(".first-story")).to_be_visible()
    pw.expect(page.locator(".recent-story")).to_have_count(0)
    pw.expect(theme).to_have_attribute("aria-pressed", "true")
    pw.expect(prompt).to_have_value(chosen)
