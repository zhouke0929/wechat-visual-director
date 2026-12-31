"""Match the editor's delivery action to its actual writes, without contacting WeChat."""

import pytest

from test_delivery_guard_browser import _copy, _freeze
from test_freeze_browser import publication_page  # noqa: F401 - isolated fixture


def _publisher(page, task_url, publisher):
    attempts = []
    receipts = []

    def fake_draft(route):
        request = route.request
        attempts.append((request.method, request.url))
        receipt = {
            "id": "test-draft",
            "revision_id": request.url.split("/")[-2],
            "provider": "wechat_api",
            "status": "succeeded",
            "media_id": "isolated-test-media-id",
        }
        receipts.append(receipt)
        route.fulfill(json={"operation": receipt})

    page.route("**/wechat-draft", fake_draft)
    if publisher == "configured":
        page.route("**/publishers/wechat/status", lambda r: r.fulfill(json={"ready": True, "warnings": []}))
        page.route(task_url + "/draft-operations", lambda r: r.fulfill(json={"items": receipts}))
    elif publisher == "unavailable":
        page.route("**/publishers/wechat/status", lambda r: r.fulfill(status=503, json={}))
    page.reload(wait_until="networkidle")
    return attempts


@pytest.mark.parametrize("publisher", ["missing", "configured", "unavailable"])
def test_editor_delivery_only_creates_a_draft_when_offered(publication_page, publisher):
    page, pw, task_url = publication_page
    configured = publisher == "configured"
    attempts = _publisher(page, task_url, publisher)

    if publisher == "unavailable":
        pw.expect(page.get_by_text("微信配置暂时无法读取").first).to_be_visible()
    label = "创建公众号草稿" if configured else "保存最终版本"
    button = page.get_by_role("button", name=label, exact=True)
    pw.expect(button).to_be_enabled()
    with page.expect_response(
        lambda r: r.url == task_url + "/publication-revisions" and r.request.method == "POST"
    ) as freeze:
        button.click()
    assert freeze.value.status == 201
    revision_id = freeze.value.json()["revision"]["id"]
    console = page.locator("#publication-console")
    pw.expect(console.get_by_role("button", name="复制图文", exact=True)).to_be_enabled()
    if configured:
        pw.expect(console.get_by_text("isolated-test-media-id", exact=True)).to_be_visible()
        api = task_url.split("/article-tasks/")[0]
        assert attempts == [("POST", f"{api}/publication-revisions/{revision_id}/wechat-draft")]
    else:
        assert attempts == []
        pw.expect(console).not_to_contain_text("可以直接保存到公众号草稿箱")
        pw.expect(console.get_by_role("link", name="下载交付包")).to_be_visible()


@pytest.mark.parametrize(("endpoint", "retry_label"), [
    ("publication-revisions", "重新加载最终版本"),
    ("draft-operations", "重新加载草稿状态"),
])
def test_frozen_delivery_read_failure_cannot_reopen_or_resend(publication_page, endpoint, retry_label):
    page, pw, task_url = publication_page
    attempts = _publisher(page, task_url, "configured")
    page.get_by_role("button", name="创建公众号草稿", exact=True).click()
    console = page.locator("#publication-console")
    receipt = console.get_by_text("isolated-test-media-id", exact=True)
    pw.expect(receipt).to_be_visible()

    # Reopen the same frozen task. Losing a read is not proof that there's no draft.
    target = f"{task_url}/{endpoint}"
    requests = []
    page.on("request", lambda request: requests.append(request))

    def unavailable(route):
        assert route.request.method == "GET"
        route.fulfill(status=503, json={})

    page.route(target, unavailable)
    page.reload(wait_until="networkidle")
    retry = page.get_by_role("button", name=retry_label, exact=True)
    pw.expect(retry).to_be_enabled()
    pw.expect(page.locator("#editor-workbench")).to_have_count(0)
    for label in ("保存最终版本", "创建公众号草稿", "保存到微信公众号草稿箱", "返回工作台继续修改", "修正后重试"):
        for button in page.get_by_role("button", name=label, exact=True).all():
            pw.expect(button).to_be_disabled()
    if endpoint == "draft-operations":
        pw.expect(console.get_by_role("button", name="复制图文", exact=True)).to_be_enabled()
        pw.expect(console.get_by_role("link", name="下载交付包")).to_be_visible()

    page.unroute(target, unavailable)
    with page.expect_response(target) as recovered:
        retry.click()
    assert recovered.value.ok
    pw.expect(retry).to_have_count(0)
    pw.expect(receipt).to_be_visible()
    pw.expect(console.get_by_role("button", name="返回工作台继续修改")).to_be_enabled()
    assert len(attempts) == 1
    assert not [r.url for r in requests if r.method not in ("GET", "HEAD", "OPTIONS")]


@pytest.mark.parametrize(("endpoint", "label"), [
    ("publication-readiness", "交付检查"),
    ("content-editor", "正文"),
])
def test_retry_only_the_missing_delivery_dependency(publication_page, endpoint, label):
    page, pw, task_url = publication_page
    target = f"{task_url}/{endpoint}"
    page.route(target, lambda route: route.fulfill(status=503, json={}), times=1)
    # Wait for both delivery reads, not for unrelated background requests to settle.
    other = "content-editor" if endpoint == "publication-readiness" else "publication-readiness"
    with page.expect_response(f"{task_url}/{other}") as healthy:
        page.reload(wait_until="domcontentloaded")
    assert healthy.value.ok
    retry = page.get_by_role("button", name="重新加载" + label, exact=True)
    pw.expect(retry).to_be_enabled()
    save = page.get_by_role("button", name="保存最终版本", exact=True)
    pw.expect(save).to_be_disabled()
    if endpoint == "publication-readiness":
        assert _copy(page, task_url).ok
    else:
        pw.expect(page.get_by_role("button", name="复制图文", exact=True)).to_be_disabled()
    requests = []
    page.on("request", lambda request: requests.append(request))
    retry.click()
    pw.expect(save).to_be_enabled()
    assert [(r.method, r.url) for r in requests if r.url.startswith(task_url)] == [("GET", target)]


def test_already_checked_cover_does_not_require_the_candidate_gallery(publication_page):
    page, pw, task_url = publication_page
    page.route("**/cover-candidates", lambda route: route.fulfill(status=503, json={}))
    page.reload(wait_until="networkidle")
    page.get_by_role("tab", name="文章封面").click()
    pw.expect(page.get_by_role("button", name="重新加载封面")).to_be_enabled()
    assert _copy(page, task_url).ok
    assert _freeze(page, task_url).status == 201
