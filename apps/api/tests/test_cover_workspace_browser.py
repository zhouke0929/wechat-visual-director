"""Exercise the built cover desk on a temporary server with local images only."""

import re

import httpx
import pytest

from test_api_workflow import _png_bytes
from test_cover_candidate_source_state import import_host_cover, version
from test_cover_concept_workflow import CASES, setup_article
from test_editor_return_browser import local_images  # noqa: F401 - in-process mock provider
from test_image_source_browser import expect_candidate_action
from test_inline_blur_browser import blur_task, live_page  # noqa: F401 - isolated app fixtures
from test_inline_integrity_browser import blur, paragraph


def open_covers(page, task):
    base, path, _ = task
    plan = page.request.get(base + path).json()["task"]["selected_plan_id"]
    url = f"{base}{path}/plans/{plan}/cover-candidates"
    workspace = page.request.get(url).json()
    assert workspace["selected_cover"] and not workspace["candidates"]
    page.get_by_role("tab", name="文章封面").click()
    return url, workspace["selected_cover"]


def expect_current(page, pw, cover):
    current = page.locator(".cover-current")
    pw.expect(current.locator("img")).to_have_count(2)
    for shape, aspect in (("wide", 900 / 383), ("square", 1)):
        image = current.locator(f"img.cover-current-{shape}")
        pw.expect(image).to_be_visible()
        pw.expect(image).to_have_attribute("src", re.compile(re.escape(cover["content_url"]) + "$"))
        pw.expect(image).to_have_css("object-fit", "cover")
        image.evaluate("image => image.decode()")
        pw.expect(image).to_have_js_property("naturalWidth", cover["width"])
        box = image.bounding_box()
        assert box["width"] / box["height"] == pytest.approx(aspect, rel=0.03)


def expect_cover_actions(page, pw, *, with_api):
    grid = page.locator(".cover-desk .cover-actions-grid")
    choices = grid.locator(".media-choice")
    names = (["用 API 生成"] if with_api else []) + ["让 Agent 生成", "上传并采用"]
    pw.expect(choices).to_have_text(names, use_inner_text=True)
    pw.expect(grid.get_by_label("上传并采用", exact=True)).to_have_count(1)
    desktop = page.viewport_size
    for width in (375, desktop["width"]):
        page.set_viewport_size({**desktop, "width": width})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert grid.evaluate("e => e.scrollWidth <= e.clientWidth")
        # Measure the rendered controls, including the upload label, not the hidden input.
        boxes = choices.evaluate_all("""els => els.map(el => {
            const {left, right, top, height} = el.getBoundingClientRect();
            const fits = el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight;
            return {left, right, top, height, fits};
        })""")
        assert all(b["fits"] and b["height"] == 44 for b in boxes), (width, boxes)
        agent, upload = boxes[-2:]
        assert agent["top"] == upload["top"] and agent["right"] < upload["left"], boxes
        if with_api:
            api = boxes[0]
            if width == 375:
                assert api["top"] + api["height"] < agent["top"], boxes
                assert (api["left"], api["right"]) == (agent["left"], upload["right"]), boxes
            else:
                assert api["top"] == agent["top"] and api["right"] < agent["left"], boxes


def test_uploaded_cover_without_candidates_has_both_previews_and_usable_actions(blur_task, live_page):
    page, pw = live_page
    url, before = open_covers(page, blur_task)
    expect_current(page, pw, before)
    desk = page.locator(".cover-desk")
    pw.expect(desk.locator(".cover-contact-sheet")).to_have_count(0)
    pw.expect(desk).not_to_contain_text(re.compile("受控|人工兜底|工作台生图未配置"))
    expect_cover_actions(page, pw, with_api=False)
    pw.expect(desk.get_by_role("button", name="用 API 生成", exact=True)).to_have_count(0)
    desk.get_by_role("button", name="让 Agent 生成").click()
    pw.expect(page.get_by_role("dialog", name="让 Agent 生成封面")).to_be_visible()
    page.keyboard.press("Escape")

    upload = desk.locator("label", has_text="上传并采用")
    with page.expect_file_chooser() as chooser:
        upload.click()
    with page.expect_response("**/missing_cover/replace-asset") as replaced:
        chooser.value.set_files({
            "name": "replacement.png", "mimeType": "image/png", "buffer": _png_bytes(900, 383),
        })
    assert replaced.value.ok, replaced.value.text()
    after = page.request.get(url).json()
    assert not after["candidates"] and after["selected_cover"]["output_sha256"] != before["output_sha256"]
    expect_current(page, pw, after["selected_cover"])


def test_generation_keeps_uploaded_cover_until_selection_then_crop_updates_both_views(
    local_images, blur_task, live_page,
):
    page, pw = live_page
    url, before = open_covers(page, blur_task)
    desk = page.locator(".cover-desk")
    expect_cover_actions(page, pw, with_api=True)
    with page.expect_response(url + "/generate") as generated:
        desk.get_by_role("button", name="用 API 生成", exact=True).click()
    assert generated.value.ok, generated.value.text()
    pending = generated.value.json()["workspace"]
    candidate, = pending["candidates"]
    assert not candidate["selected"] and pending["selected_cover"] == before
    card = desk.locator(".cover-contact-sheet article")
    pw.expect(card).to_be_visible()
    expect_current(page, pw, before)

    adjust = card.get_by_role("button", name="调整封面显示区")
    adopt = card.get_by_role("button", name="采用", exact=True)
    expect_candidate_action(pw, adjust)
    expect_candidate_action(pw, adopt)
    adjust.click()
    dialog = page.get_by_role("dialog", name="调整封面显示区")
    dialog.get_by_role("slider").press("End")
    page.keyboard.press("Escape")
    pw.expect(dialog).to_be_hidden()
    pw.expect(adjust).to_be_focused()
    assert page.request.get(url).json()["selected_cover"] == before
    expect_current(page, pw, before)

    candidate_url = url + "/" + candidate["id"]
    with page.expect_response(candidate_url + "/select") as adopted:
        adopt.click()
    assert adopted.value.ok, adopted.value.text()
    selected = adopted.value.json()["workspace"]["selected_cover"]
    assert selected["output_sha256"] != before["output_sha256"]
    pw.expect(card.get_by_role("button", name="已采用")).to_be_disabled()
    expect_current(page, pw, selected)

    adjust.click()
    pw.expect(dialog.get_by_role("slider")).to_have_value("1")
    dialog.get_by_role("slider").press("End")
    with page.expect_response(candidate_url + "/crop") as cropped:
        dialog.get_by_role("button", name="保存显示区并采用").click()
    assert cropped.value.ok, cropped.value.text()
    result = cropped.value.json()["workspace"]
    assert result["selected_cover"]["output_sha256"] != selected["output_sha256"]
    assert result["candidates"][0]["output_sha256"] == candidate["output_sha256"]
    expect_current(page, pw, result["selected_cover"])


@pytest.mark.parametrize("with_cover", [False, True], ids=["no-image", "adopted-agent-cover"])
def test_editing_the_source_quote_only_flags_existing_images_and_allows_generation(
    local_images, blur_task, live_page, with_cover,
):
    page, pw = live_page
    base = blur_task[0]
    before = None
    with httpx.Client(base_url=base, trust_env=False) as client:
        url, plan, _ = setup_article(client, CASES[0], with_concept=True)
        if with_cover:
            imported = import_host_cover(client, plan).raise_for_status().json()["candidate"]
            selected = client.post(
                f"{plan}/cover-candidates/{imported['id']}/select",
                json={"expected_task_version": version(client, url)},
            )
            before = selected.raise_for_status().json()["workspace"]["selected_cover"]
        page.goto(base + client.get(url).json()["review_path"], wait_until="networkidle")
    covers = base + plan + "/cover-candidates"
    page.get_by_role("tab", name="内容校对", exact=True).click()
    page.get_by_role("tab", name="文章封面").click()
    quote = paragraph(page).filter(has_text=CASES[0][0])
    with page.expect_response(covers) as refreshed:
        quote.fill("取下叶子后，这次纸上没有留下叶脉。")
        blur(page)
    workspace = refreshed.value.json()
    assert workspace["cover_source_status"] == "source_changed"
    assert workspace["selected_cover"] == before and bool(workspace["candidates"]) == with_cover
    page.wait_for_load_state("networkidle")
    desk = page.locator(".cover-desk")
    pw.expect(desk.get_by_role("img", name="原稿图片 1")).to_be_visible()
    if with_cover:
        pw.expect(desk.locator(".cover-source-notice")).to_be_visible()
        expect_current(page, pw, before)
    else:
        pw.expect(desk.locator(".cover-current, .cover-source-notice")).to_have_count(0)
    with page.expect_response(covers + "/generate") as generated:
        desk.get_by_role("button", name="用 API 生成", exact=True).click()
    assert generated.value.ok, generated.value.text()
    assert generated.value.json()["workspace"]["selected_cover"] == before
    pw.expect(desk.locator(".cover-contact-sheet article")).to_have_count(len(workspace["candidates"]) + 1)
