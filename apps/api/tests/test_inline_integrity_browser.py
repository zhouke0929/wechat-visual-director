"""Round-trip isolated Workbench edits, including interrupted and concurrent tabs."""

import pytest

from test_agent_image_authority import authored_brief
from test_inline_blur_browser import blur_task, live_page, reload_proof  # noqa: F401 - shared isolated app fixtures
from test_logic_path_pilot import ITEMS


def paragraph(page):
    return page.frame_locator("iframe.preview-frame").get_by_role("textbox", name="直接编辑正文段落")


def saved(response):
    return response.request.method == "PATCH" and response.url.endswith("/content-editor")


def content(task, page, block_id="block-002"):
    base, url, _ = task
    data = page.request.get(base + url + "/content-editor").json()
    return next(block["content"] for block in data["blocks"] if block["block_id"] == block_id)


def blur(page):
    with page.expect_response(saved, timeout=5000) as response:
        page.locator(".preview-simulation-note").click()
    assert response.value.ok, response.value.text()


@pytest.mark.parametrize("key", ("Enter", "Shift+Enter", "paste"))
def test_multiline_input_round_trips(blur_task, live_page, key):
    page, pw = live_page
    field = paragraph(page)
    field.fill("第一句")
    field.press("End")
    expected = "第一句\n第二句"
    if key == "paste":
        expected += "\n\n**重点**结束"
        # Exercise the real paste handler without replacing the OS clipboard.
        field.evaluate("""(el, text) => {
            const clipboardData = new DataTransfer();
            clipboardData.setData("text/plain", text);
            el.dispatchEvent(new ClipboardEvent("paste", {clipboardData, bubbles:true, cancelable:true}));
        }""", expected[3:])
    else:
        field.press(key)
        page.keyboard.insert_text("第二句")
    blur(page)
    assert content(blur_task, page) == expected
    reload_proof(page)
    pw.expect(field.locator("br")).to_have_count(expected.count("\n"))
    assert field.inner_text() == expected.replace("**", "")
    if key == "paste":
        pw.expect(field.locator("strong")).to_have_text("重点")


def test_emphasis_and_duplicate_items_keep_their_positions(blur_task, live_page):
    page, pw = live_page
    field = paragraph(page)
    field.fill("**重点**")
    blur(page)
    reload_proof(page)
    field.click()
    field.press("End")
    page.keyboard.insert_text("词")
    blur(page)
    assert content(blur_task, page) == "**重点词**"
    reload_proof(page)
    pw.expect(field).to_have_text("重点词")
    third = page.frame_locator("iframe.preview-frame").get_by_role("textbox", name="直接编辑编号列表第 3 项")
    third.fill("先**加粗**再继续。")
    blur(page)
    reload_proof(page)
    third.press("Home")
    page.keyboard.insert_text("前面")
    third.press("End")
    page.keyboard.insert_text("后面")
    blur(page)
    reload_proof(page)
    pw.expect(third.locator("strong")).to_have_text("加粗")
    assert content(blur_task, page, blur_task[2]) == [*ITEMS[:2], "前面先**加粗**再继续。后面", ITEMS[3]]
    third.focus()
    third.locator("strong").evaluate("el => getSelection().collapse(el.firstChild, el.textContent.length)")
    page.keyboard.press("Shift+Enter")
    blur(page)
    assert content(blur_task, page, blur_task[2])[2] == "前面先**加粗**\n再继续。后面"
    reload_proof(page)
    pw.expect(third.locator("strong")).to_have_text("加粗")
    assert third.inner_text() == "前面先加粗\n再继续。后面"


LINK_TARGET = "https://example.org/read_(2)?a=1&b=2"


@pytest.mark.parametrize("source", [
    rf"请按[**指南**]({LINK_TARGET})检查*原件*，**保留\*星号\***。",
    f"[**指南**]({LINK_TARGET})",
    "*仅强调*",
])
def test_edited_prose_keeps_link_emphasis_and_literal_stars(blur_task, live_page, source):
    page, pw = live_page
    field = paragraph(page)
    field.fill(source)
    blur(page)
    reload_proof(page)
    # A live editor must enclose the formatting elements, not just match
    # the text of their deepest descendant.
    if "指南" in source:
        pw.expect(field.locator("a")).to_have_attribute("href", LINK_TARGET)
        pw.expect(field.locator("a strong")).to_have_text("指南")
    if "原件" in source:
        pw.expect(field.locator("em")).to_have_text("原件")
        pw.expect(field).to_have_text("请按指南检查原件，保留*星号*。")
    first = field.locator("a strong" if "指南" in source else "em")
    field.focus()
    first.evaluate("el => getSelection().collapse(el.firstChild, 1)")
    page.keyboard.insert_text("新")
    blur(page)
    edited = source.replace("指南", "指新南").replace("仅强调", "仅新强调")
    assert content(blur_task, page) == edited
    reload_proof(page)
    pw.expect(first).to_have_text("指新南" if "指南" in source else "仅新强调")
    if source.startswith("["):
        # Chromium retains the surrounding bold when replacing the label.
        field.fill("*新名称*")
        blur(page)
        reload_proof(page)
        pw.expect(field.locator("a")).to_have_attribute("href", LINK_TARGET)
        pw.expect(field.locator("em")).to_have_text("新名称")


@pytest.mark.parametrize("blur_task", ["references"], indirect=True)
def test_edit_reference_when_label_repeats_previous_domain(blur_task, live_page):
    page, pw = live_page
    frame = page.frame_locator("iframe.preview-frame")
    second = frame.get_by_role("textbox", name="直接编辑参考来源第 2 项")
    pw.expect(second.locator("a")).to_have_attribute("href", "https://example.org/full?a=1&b=2")
    block = second.get_attribute("data-workbench-inline-block-id")
    first = frame.get_by_role("textbox", name="直接编辑参考来源第 1 项")
    first.fill("新版说明")
    blur(page)
    assert content(blur_task, page, block) == [
        "[新版说明](https://example.org/start)",
        "[example.org](https://example.org/full?a=1&b=2)",
    ]


def test_ime_does_not_save_uncommitted_candidates(blur_task, live_page):
    page, pw = live_page
    field = paragraph(page)
    requests = []
    page.on("request", lambda r: requests.append(r.post_data_json["content"])
            if r.method == "PATCH" and r.url.endswith("/content-editor") else None)
    field.fill("确认")
    field.press("End")
    cdp = page.context.new_cdp_session(page)
    cdp.send("Input.imeSetComposition", {"text": "zhong", "selectionStart": 5, "selectionEnd": 5})
    pw.expect(field).to_have_text("确认zhong")
    page.wait_for_timeout(850)  # Longer than the autosave debounce.
    assert requests == []
    cdp.send("Input.insertText", {"text": "中文"})
    blur(page)
    assert requests == ["确认中文"]
    reload_proof(page)
    pw.expect(field).to_have_text("确认中文")


def local_body_keys(page):
    return page.evaluate("""() => Object.keys(localStorage)
        .filter(key => key.startsWith('wvd:edits:') && key.includes(':body:'))""")


def offline(route):
    if route.request.method == "PATCH":
        route.fulfill(status=503, json={"error": {"message": "合成断线"}})
    else:
        route.continue_()


@pytest.mark.parametrize("leave", ["refresh", "close", "history"])
def test_interrupted_input_recoverable_without_overwriting(blur_task, live_page, leave):
    page, pw = live_page
    url, context = page.url, page.context
    context.route("**/content-editor", offline)
    original = content(blur_task, page)
    text = "刚输入的字。\n下一行也保留。"
    field = paragraph(page)
    field.fill(text)
    if leave == "refresh":
        page.reload(wait_until="networkidle")
    elif leave == "history":
        page.get_by_role("link", name="最近任务").click()
        page.get_by_role("link", name="带重复内容的交付试点").click()
    else:
        page = context.new_page()
        field.page.close()
        page.goto(url, wait_until="networkidle")
    pw.expect(page.get_by_role("tab", name="内容校对", exact=True)).to_have_attribute("aria-selected", "true")
    pw.expect(paragraph(page)).to_have_text(original)
    copy = page.get_by_role("textbox", name="本地未保存正文")
    pw.expect(copy).to_be_visible()
    pw.expect(copy).to_have_value(text)
    assert content(blur_task, page) == original
    page.get_by_role("button", name="丢弃本地副本").click()
    assert local_body_keys(page) == []
    page.reload(wait_until="networkidle")
    pw.expect(page.get_by_role("tab", name="手机预览", exact=True)).to_have_attribute("aria-selected", "true")
    pw.expect(page.get_by_role("textbox", name="本地未保存正文")).to_have_count(0)


def test_two_windows_can_copy_local_words_and_read_new_version(blur_task, live_page):
    page, pw = live_page
    other = page.context.new_page()
    other.goto(page.url, wait_until="networkidle")
    other.get_by_role("tab", name="内容校对", exact=True).click()
    server = "另一个窗口先确认的版本。"
    local = "我这里的最后一句。"
    paragraph(other).fill(server)
    blur(other)
    other.close()
    pw.expect(paragraph(page)).not_to_have_text(server)
    page.evaluate("""() => Object.defineProperty(navigator.clipboard, 'writeText',
                  {value: async text => {window.copiedText = text;}})""")
    with page.expect_response(lambda r: saved(r) and r.status == 409):
        paragraph(page).fill(local)
        page.locator(".preview-simulation-note").click()
    pw.expect(page.locator(".preview-editing-note")).to_have_attribute("data-state", "error")
    pw.expect(paragraph(page)).to_have_text(local)
    page.get_by_role("button", name="复制本地文字").click(timeout=4000)
    assert page.evaluate("window.copiedText") == local
    page.get_by_role("button", name="查看新版").click()
    pw.expect(paragraph(page)).to_have_text(server)
    pw.expect(page.get_by_role("textbox", name="本地未保存正文")).to_have_value(local)
    assert content(blur_task, page) == server
    paragraph(page).fill("确认新版后继续写。")
    blur(page)
    assert len(local_body_keys(page)) == 1  # Previous version still belongs to the author.
    page.get_by_role("button", name="丢弃本地副本").click()
    assert local_body_keys(page) == []
    assert content(blur_task, page) == "确认新版后继续写。"


def test_other_tasks_or_plans_do_not_override_the_desktop_preview(blur_task, live_page):
    page, pw = live_page
    base, url, _ = blur_task
    editor = page.request.get(base + url + "/content-editor").json()
    foreign = [
        f'wvd:edits:{editor["task_id"]}:body:other-plan:1:writer:block-002',
        f'wvd:edits:other-task:body:{editor["plan_id"]}:1:writer:block-002',
    ]
    page.evaluate("keys => keys.forEach(key => localStorage.setItem(key, JSON.stringify('另一份稿件')))", foreign)
    page.reload(wait_until="networkidle")
    pw.expect(page.get_by_role("tab", name="手机预览", exact=True)).to_have_attribute("aria-selected", "true")
    pw.expect(page.get_by_role("textbox", name="本地未保存正文")).to_have_count(0)
    assert sorted(local_body_keys(page)) == sorted(foreign)


def test_switch_theme_immediately_saves_then_cleans_copy(blur_task, live_page):
    page, pw = live_page
    text = "换主题前的一句。"
    field = paragraph(page)
    field.fill(text)
    assert len(local_body_keys(page)) == 1
    page.locator('button[data-theme="structured_grid"]').click()
    pw.expect(page.locator("[data-current-theme]")).to_have_attribute("data-current-theme", "structured_grid")
    pw.expect(field).to_have_text(text)
    assert local_body_keys(page) == []
    assert content(blur_task, page) == text
    reload_proof(page)
    pw.expect(field).to_have_text(text)
    pw.expect(page.get_by_role("textbox", name="本地未保存正文")).to_have_count(0)


def test_deleting_task_only_clears_its_own_local_copies(blur_task, live_page):
    page, pw = live_page
    page.route("**/content-editor", offline)
    other = "wvd:edits:unrelated:body:1"
    page.evaluate("key => localStorage.setItem(key, 'keep')", other)
    paragraph(page).fill("离开前最后几个字")
    assert len(local_body_keys(page)) == 2
    page.get_by_role("link", name="最近任务").click()
    page.get_by_role("button", name="管理历史任务").click()
    page.get_by_role("checkbox").click()
    page.get_by_role("button", name="删除所选").click()
    page.get_by_role("button", name="确认永久删除").click()
    pw.expect(page.get_by_text("已删除 1 个历史任务。")).to_be_visible()
    assert local_body_keys(page) == [other]


def test_storage_quota_error_keeps_copyable_words_until_saved(blur_task, live_page):
    page, pw = live_page
    page.evaluate("""() => {
        Storage.prototype.setItem = () => { throw new DOMException("Full", "QuotaExceededError"); };
    }""")
    page.route("**/content-editor", offline)
    field = paragraph(page)
    with page.expect_response(lambda r: saved(r) and r.status == 503):
        field.fill("存储空间不足时仍可复制")
        page.locator(".preview-simulation-note").click()
    pw.expect(page.get_by_text("浏览器无法暂存", exact=False)).to_be_visible()
    pw.expect(page.get_by_role("textbox", name="本地未保存正文")).to_have_value("存储空间不足时仍可复制")
    page.unroute("**/content-editor", offline)
    field.fill("恢复网络后继续保存。")
    blur(page)
    pw.expect(page.get_by_role("textbox", name="本地未保存正文")).to_have_count(0)
    assert content(blur_task, page) == "恢复网络后继续保存。"


def test_old_ack_cannot_clear_newer_same_text(blur_task, live_page):
    page, pw = live_page
    requests = []

    def hold(route):
        if route.request.method == "PATCH":
            requests.append(route)
        else:
            route.continue_()

    def wait_for_route(index):
        # Playwright emits the request event just before dispatching its route.
        for _ in range(100):
            if len(requests) > index:
                return requests[index]
            page.wait_for_timeout(40)
        pytest.fail(f"missing save request {index}")

    page.route("**/content-editor", hold)
    field = paragraph(page)
    field.fill("甲")
    page.locator(".preview-simulation-note").click()
    first = wait_for_route(0)
    field.fill("乙")
    page.wait_for_timeout(800)  # Queue B behind the held A.
    field.fill("甲")
    first.continue_()
    page.locator(".preview-simulation-note").click()
    second = wait_for_route(1)
    assert len(local_body_keys(page)) == 1
    assert second.request.post_data_json["content"] == "乙"
    second.continue_()
    last = wait_for_route(2)
    assert last.request.post_data_json["expected_revision"] == 2
    assert len(local_body_keys(page)) == 1
    last.continue_()
    pw.expect(page.locator(".preview-editing-note")).to_have_attribute("data-state", "saved")
    assert local_body_keys(page) == []
    assert content(blur_task, page) == "甲"


def test_edit_during_initial_load_uses_matching_artifact_and_content_revision(blur_task, live_page):
    page, pw = live_page
    a = page.context.new_page()
    pending = []
    a.route("**/content-editor", lambda route: pending.append(route), times=1)
    a.goto(page.url, wait_until="domcontentloaded")
    second = "另一窗口保存的第二项。"
    third = "当前窗口只改第三项。"
    frame = a.frame_locator("iframe.preview-frame")
    pw.expect(frame.locator('[data-editor-step-ref$=":item:1"]')).to_have_text(ITEMS[1])
    second_field = f'[data-workbench-inline-block-id="{blur_task[2]}"][aria-label="直接编辑编号列表第 2 项"]'
    page.frame_locator("iframe.preview-frame").locator(second_field).fill(second)
    blur(page)
    assert pending
    pending[0].continue_()
    a.wait_for_load_state("networkidle")
    a.get_by_role("tab", name="内容校对", exact=True).click()
    frame.get_by_role("textbox", name="直接编辑编号列表第 3 项").fill(third)
    blur(a)
    assert content(blur_task, a, blur_task[2]) == [ITEMS[0], second, third, ITEMS[3]]
    reload_proof(a)
    pw.expect(frame.locator(second_field)).to_have_text(second)


@pytest.mark.parametrize("values", [("**相同**", "相同"), ("相同", "**相同**")])
@pytest.mark.parametrize("plain_variant", [False, True])
def test_comparison_repeats_bind_disjoint_fields_in_source_order(blur_task, live_page, values, plain_variant):
    page, pw = live_page
    base = blur_task[0]
    md = "# 比较两个结果\n\n先逐项看看。\n\n" + "\n\n".join(values)
    api = base + "/api/v1/article-tasks"
    task = page.request.post(api, multipart={
        "markdown_file": {"name": "pair.md", "mimeType": "text/markdown", "buffer": md.encode()},
    }).json()["task"]
    url = f'{api}/{task["id"]}'
    context = page.request.get(url + "/editorial-brief/context")
    assert context.ok, context.text()
    ids = ["block-003", "block-004"]
    brief = authored_brief([])
    brief["source_binding"] = context.json()["context"]["source_binding"]
    brief["sections"] = [dict(component_intent="comparison_card", source_block_ids=ids, semantic_role="comparison",
                              visual_priority="high", reasoning="并列展示这两次实验的结果。")]
    generated = page.request.post(url + "/generate-plans", data={
        "mode": "start", "expected_task_version": task["version"], "planner": "host_agent", "editorial_brief": brief,
    })
    assert generated.ok, generated.text()
    plan, = page.request.get(url + "/plans").json()["plans"]
    selected = page.request.post(f'{url}/plans/{plan["id"]}/select', data={
        "plan_id": plan["id"], "expected_task_version": page.request.get(url).json()["task"]["version"],
    })
    assert selected.ok, selected.text()
    if plain_variant:
        slot, = plan["slots"]
        changed = page.request.patch(f'{url}/plans/{plan["id"]}/slots/{slot["slot_id"]}', data={
            "expected_plan_revision": plan["revision"], "variant": "plain_comparison",
        })
        assert changed.ok, changed.text()
    page.goto(f'{base}/tasks/{task["id"]}', wait_until="networkidle")
    page.get_by_role("tab", name="内容校对", exact=True).click()
    frame = page.frame_locator("iframe.preview-frame")
    fields = frame.locator('[data-editor-block-type="component:comparison_card"] [data-workbench-inline-block-id]')
    pw.expect(fields).to_have_count(2)
    assert fields.evaluate_all("els => els.map(e => e.dataset.workbenchInlineBlockId)") == ids
    assert fields.evaluate_all("els => !els[0].contains(els[1])")
    plain = values.index("相同")
    fields.nth(plain).fill("只改这一边")
    blur(page)
    reload_proof(page)
    expected = list(values)
    expected[plain] = "只改这一边"
    assert [b["content"] for b in page.request.get(url + "/content-editor").json()["blocks"]
            if b["block_id"] in ids] == expected
    pw.expect(fields.nth(plain)).to_have_text("只改这一边")
