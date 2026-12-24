"""Deliver only what the author reviewed. Two real tabs, isolated app, no external writes."""

import pytest

from test_api_workflow import _png_bytes
from test_freeze_browser import _draft, _edit_metadata, publication_page  # noqa: F401 - isolated fixture


def _other(page):
    other = page.context.new_page()
    other.goto(page.url, wait_until="networkidle")
    return other


def _freeze(page, url, name="保存最终版本"):
    with page.expect_response(
        lambda r: r.url == url + "/publication-revisions" and r.request.method == "POST"
    ) as result:
        page.get_by_role("button", name=name, exact=True).click()
    return result.value


def _copy(page, url):
    # Exercise the real payload request and promise-backed ClipboardItem, not the OS clipboard.
    page.evaluate("""() => Object.defineProperty(navigator.clipboard, 'write', {
        configurable:true, value: async ([item]) => {
            window.copied = await (await item.getType('text/html')).text();
        }
    })""")
    with page.expect_response(url + "/clipboard?*") as result:
        page.get_by_role("button", name="复制图文", exact=True).click()
    return result.value


def _assert_conflict(page, pw, url):
    pw.expect(page.get_by_role("link", name="查看新版")).to_be_visible()
    assert not page.evaluate("Boolean(window.copied)")
    assert page.request.get(url + "/publication-revisions").json()["items"] == []
    assert page.request.get(url + "/draft-operations").json()["items"] == []


def _paragraph(page):
    return page.frame_locator("iframe.preview-frame").locator('p[contenteditable="true"]').first


def test_stale_theme_cannot_freeze_or_start_a_draft(publication_page):
    page, pw, url = publication_page
    attempts = []

    def block_draft(route):
        attempts.append(route.request.url)
        route.fulfill(status=503, json={"error": {"message": "测试中禁止调用发布器"}})

    page.route("**/wechat-draft", block_draft)
    page.route("**/publishers/wechat/status", lambda route: route.fulfill(json={"ready": True}))
    page.reload(wait_until="networkidle")
    label = page.locator("[data-current-theme]")
    pw.expect(label).to_have_text("理性网格")
    other = _other(page)
    other.get_by_role("button", name="手绘玩具绘本", exact=True).click()
    pw.expect(other.locator("[data-current-theme]")).to_have_text("手绘玩具绘本")
    pw.expect(label).to_have_text("理性网格")
    author, _, _ = _edit_metadata(page)
    author.fill("作者甲")
    response = _freeze(page, url, "创建公众号草稿")
    assert response.status == 409, response.json().get("revision", {}).get("plan_revision")
    _assert_conflict(page, pw, url)
    assert not attempts
    pw.expect(label).to_have_text("理性网格")
    pw.expect(author).to_have_value("作者甲")
    with page.context.expect_page() as opened:
        page.get_by_role("link", name="查看新版").click()
    reviewed = opened.value
    reviewed.wait_for_load_state("networkidle")
    pw.expect(reviewed.locator("[data-current-theme]")).to_have_text("手绘玩具绘本")
    confirmed = _freeze(reviewed, url)
    assert confirmed.status == 201, confirmed.text()
    assert confirmed.json()["revision"]["metadata"]["author"] == "作者甲"


@pytest.mark.parametrize("changed", ["image", "body"])
def test_stale_working_copy_requires_another_look(publication_page, changed):
    page, pw, url = publication_page
    other = _other(page)
    if changed == "image":
        other.get_by_role("tab", name="配图审核").click()
        other.locator('.image-upload-button input').first.set_input_files(
            {"name": "green.png", "mimeType": "image/png", "buffer": _png_bytes()}
        )
        pw.expect(other.get_by_text("人工图片已替换并自动采用", exact=False)).to_be_visible()
        other.get_by_role("dialog", name="图片大图审核").get_by_role("button", name="关闭", exact=True).click()
    else:
        other.get_by_role("tab", name="内容校对", exact=True).click()
        _paragraph(other).fill("另一个窗口的段落。")
        with other.expect_response(url + "/content-editor"):
            other.locator(".preview-simulation-note").click()
    response = _copy(page, url)
    assert response.status == 409
    _assert_conflict(page, pw, url)
    copied = _copy(other, url)
    assert copied.ok, copied.text()
    if changed == "image":
        assert copied.json()["image_count"] == 1
    else:
        assert "另一个窗口的段落。" in copied.json()["text"]


def test_stale_metadata_is_not_used_for_freeze(publication_page):
    page, pw, url = publication_page
    other = _other(page)
    author, _, _ = _edit_metadata(other)
    with other.expect_response(url + "/publication-draft"):
        author.fill("作者乙")
    assert _copy(page, url).ok  # The clipboard does not include publication fields.
    page.evaluate("delete window.copied")
    response = _freeze(page, url)
    assert response.status == 409
    _assert_conflict(page, pw, url)
    assert _draft(page, url)["author"] == "作者乙"


def test_saving_own_text_does_not_acknowledge_a_different_cover(publication_page):
    page, pw, url = publication_page
    page.get_by_role("tab", name="内容校对", exact=True).click()
    before = page.request.get(url).json()["delivery_guard"]
    other = _other(page)
    other.get_by_role("tab", name="文章封面").click()
    other.get_by_role("button", name="直接使用主题封面").click()
    pw.expect(other.get_by_text("已采用主题封面", exact=False)).to_be_visible()
    _paragraph(page).fill("保留这句刚刚写进来的正文。")
    with page.expect_response(url + "/content-editor") as saved:
        response = _freeze(page, url)
    after = saved.value.json()["delivery_guard"]
    assert after["cover_hash"] != before["cover_hash"]
    assert response.request.post_data_json["expected_delivery_guard"] == dict(after, cover_hash=before["cover_hash"])
    assert response.status == 409
    _assert_conflict(page, pw, url)
    pw.expect(_paragraph(page)).to_have_text("保留这句刚刚写进来的正文。")
    copied = _copy(page, url)
    assert copied.ok and "保留这句刚刚写进来的正文。" in copied.json()["text"]


def test_theme_changed_during_local_input_preserves_local_words(publication_page):
    page, pw, url = publication_page
    page.get_by_role("tab", name="内容校对", exact=True).click()
    other = _other(page)
    other.get_by_role("button", name="手绘玩具绘本", exact=True).click()
    pw.expect(other.locator("[data-current-theme]")).to_have_text("手绘玩具绘本")
    with page.expect_response(url + "/content-editor") as saved:
        _paragraph(page).fill("尚未确认的本地输入。")
        page.get_by_role("button", name="保存最终版本", exact=True).click()
    assert saved.value.status == 409
    pw.expect(page.get_by_role("textbox", name="本地未保存正文")).to_have_value("尚未确认的本地输入。")
    pw.expect(page.get_by_role("button", name="查看新版")).to_be_visible()
    assert page.request.get(url + "/publication-revisions").json()["items"] == []


def test_unselected_cover_candidate_does_not_block_unchanged_proof(publication_page):
    page, _, url = publication_page
    plan = page.request.get(url).json()["task"]["selected_plan_id"]
    plan_url = f"{url}/plans/{plan}"
    request, = page.request.get(plan_url + "/host-image-context?asset_type=cover").json()["requests"]
    received = page.request.post(plan_url + "/cover-candidates/host-import", multipart={
        **{key: str(request[key]) for key in ("request_id", "expected_plan_revision", "expected_cover_candidate_count")},
        "image_file": {"name": "new.png", "mimeType": "image/png", "buffer": _png_bytes(color=(20, 50, 90))},
    })
    assert received.ok, received.text()
    assert not received.json()["workspace"]["candidates"][0]["selected"]
    assert _copy(page, url).ok
    frozen = _freeze(page, url)
    assert frozen.ok, frozen.text()


def test_changed_before_iframe_response_never_enables_delivery(publication_page):
    page, pw, url = publication_page
    other = _other(page)
    held = []
    page.route("**/render-artifacts/*/content?expected_body_hash=*", lambda route: held.append(route), times=1)
    with page.expect_request("**/render-artifacts/*/content?expected_body_hash=*"):
        page.reload(wait_until="domcontentloaded")
    pw.expect(page.get_by_role("button", name="保存最终版本", exact=True)).to_be_disabled()
    other.get_by_role("button", name="手绘玩具绘本", exact=True).click()
    pw.expect(other.locator("[data-current-theme]")).to_have_text("手绘玩具绘本")
    with page.expect_response(lambda r: r.status == 409 and "expected_body_hash=" in r.url):
        held[0].continue_()
    _assert_conflict(page, pw, url)
    pw.expect(page.get_by_role("button", name="复制图文", exact=True)).to_be_disabled()
    pw.expect(page.get_by_role("button", name="保存最终版本", exact=True)).to_be_disabled()


def test_theme_changed_between_loading_plan_and_editor_is_not_silently_accepted(publication_page):
    page, pw, url = publication_page
    other = _other(page)
    held = []
    page.route(url + "/content-editor", lambda route: held.append(route), times=1)
    with page.expect_request(url + "/content-editor"):
        page.reload(wait_until="domcontentloaded")
    pw.expect(page.locator("[data-current-theme]")).to_have_text("理性网格")
    other.get_by_role("button", name="手绘玩具绘本", exact=True).click()
    pw.expect(other.locator("[data-current-theme]")).to_have_text("手绘玩具绘本")
    held[0].continue_()
    page.wait_for_load_state("networkidle")
    _assert_conflict(page, pw, url)
    pw.expect(page.get_by_role("button", name="复制图文", exact=True)).to_be_disabled()
    pw.expect(page.get_by_role("button", name="保存最终版本", exact=True)).to_be_disabled()
