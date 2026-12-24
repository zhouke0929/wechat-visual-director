"""A failed media read must not take the proof or the other desk down with it."""

import httpx
import pytest

from test_cover_candidate_source_state import import_host_cover
from test_editor_return_browser import NOTICE, return_to
from test_image_source_binding import CHAIR, article, returned
from test_inline_blur_browser import blur_task, live_page  # noqa: F401 - isolated Workbench fixtures
from test_inline_integrity_browser import blur, content, paragraph


PANELS = {
    "封面": ("cover-candidates", "文章封面", ".cover-contact-sheet article"),
    "配图": ("image-slots", "配图审核", ".candidate-preview-button"),
}
EDIT = "仍然可以校对这段正文。"


@pytest.fixture
def media_task(blur_task):
    base = blur_task[0]
    with httpx.Client(base_url=base, trust_env=False) as agent:
        url, plan = article(agent)
        # Bind both images to the first paragraph so a saved edit rechecks either desk.
        agent.patch(plan + "/cover-concept", json={
            "expected_plan_revision": agent.get(plan).json()["plan"]["revision"],
            "cover_concept": {
                "source_refs": [{"block_id": "block-002", "quote": CHAIR}],
                "scene": "一束阳光穿过窗棂，落在木椅的椅背上。",
            },
        }).raise_for_status()
        image, = agent.get(plan + "/host-image-context").json()["requests"]
        returned(agent, plan, image).raise_for_status()
        import_host_cover(agent, plan).raise_for_status()
        return base, url, base + plan, base + agent.get(url).json()["review_path"]


def unavailable(route):
    assert route.request.method == "GET"
    route.fulfill(status=503, json={"detail": "暂时无法读取"})


def retry_panel(page, pw, plan, panel, *, source_changed=True):
    endpoint, _, card = PANELS[panel]
    target = plan + "/" + endpoint
    retry = page.get_by_role("button", name="重新加载" + panel, exact=True)
    pw.expect(retry).to_be_enabled()
    requests = []
    page.on("request", lambda request: requests.append(request))
    with page.expect_response(target) as failed:
        retry.click()
    assert failed.value.status == 503
    pw.expect(retry).to_be_enabled()
    page.unroute(target, unavailable)
    with page.expect_response(target) as recovered:
        retry.click()
    assert recovered.value.ok
    pw.expect(retry).to_have_count(0)
    pw.expect(page.locator(card)).to_be_visible()
    # The old card may have stayed on screen: prove the new response was applied.
    changed = "正文有改动，可以看看封面是否还合适。" if panel == "封面" else "依据的正文已修改"
    notice = page.get_by_text(changed, exact=True)
    if source_changed:
        pw.expect(notice).to_be_visible()
    else:
        pw.expect(notice).to_have_count(0)
    # Reads for thumbnails are fine. Neither retry should generate, accept, refresh
    # the sibling panel, or reload the page with the still-active manuscript.
    assert not any(r.is_navigation_request() and r.frame == page.main_frame for r in requests)
    assert [(r.method, r.url) for r in requests if r.url.startswith(plan + "/")] == [
        ("GET", target), ("GET", target),
    ]


@pytest.mark.parametrize("panel", PANELS, ids=["cover", "images"])
def test_initial_panel_failure_preserves_autosave_and_sibling(media_task, live_page, panel):
    page, pw = live_page
    base, url, plan, review = media_task
    endpoint, tab, _ = PANELS[panel]
    _, sibling_tab, sibling_card = PANELS[next(key for key in PANELS if key != panel)]
    target = plan + "/" + endpoint
    page.route(target, unavailable)
    with page.expect_response(target) as failed:
        page.goto(review, wait_until="networkidle")
    assert failed.value.status == 503
    page.get_by_role("tab", name="内容校对", exact=True).click()
    field = paragraph(page).first
    pw.expect(field).to_be_editable(timeout=3000)
    field.fill(EDIT)
    blur(page)
    assert content((base, url, None), page) == EDIT
    page.get_by_role("tab", name=sibling_tab).click()
    pw.expect(page.locator(sibling_card)).to_be_visible()
    page.get_by_role("tab", name=tab).click()
    retry_panel(page, pw, plan, panel)
    pw.expect(field).to_have_text(EDIT)
    assert content((base, url, None), page) == EDIT


@pytest.mark.parametrize("panel", PANELS, ids=["cover", "images"])
def test_panel_refresh_failure_after_save_is_retryable(media_task, live_page, panel):
    page, pw = live_page
    base, url, plan, review = media_task
    page.goto(review, wait_until="networkidle")
    page.get_by_role("tab", name="内容校对", exact=True).click()
    endpoint, tab, card = PANELS[panel]
    page.get_by_role("tab", name=tab).click()
    pw.expect(page.locator(card)).to_be_visible()
    target = plan + "/" + endpoint
    page.route(target, unavailable)
    field = paragraph(page).first
    field.fill(EDIT)
    with page.expect_response(target, timeout=5000) as failed:
        blur(page)
    assert failed.value.status == 503
    assert content((base, url, None), page) == EDIT
    retry_panel(page, pw, plan, panel)
    pw.expect(field).to_have_text(EDIT)


def test_cover_retry_does_not_repeat_a_successful_theme_switch(media_task, live_page):
    page, pw = live_page
    _, _, plan, review = media_task
    page.goto(review, wait_until="networkidle")
    page.get_by_role("tab", name="内容校对", exact=True).click()
    writes = []
    page.on("request", lambda r: writes.append((r.method, r.url)) if r.method != "GET" else None)
    covers = plan + "/cover-candidates"
    page.route(covers, unavailable)
    with page.expect_response(covers) as failed, page.expect_response(plan + "/theme") as switched:
        page.locator('button[data-theme="structured_grid"]').click()
    assert switched.value.ok and failed.value.status == 503
    pw.expect(page.locator("#workbench-theme-picker").get_by_role("status")).to_contain_text("已切换为")
    pw.expect(page.locator("[data-current-theme]")).to_have_attribute("data-current-theme", "structured_grid")
    pw.expect(paragraph(page).first).to_be_editable()
    page.get_by_role("tab", name="配图审核").click()
    pw.expect(page.locator(".candidate-preview-button")).to_be_visible()
    page.get_by_role("tab", name="文章封面").click()
    retry_panel(page, pw, plan, "封面", source_changed=False)
    assert writes == [("PATCH", plan + "/theme")]
    stored = page.request.get(plan).json()["plan"]
    assert stored["visual_system"] == "structured_grid"
    assert stored["revision"] == switched.value.json()["plan"]["revision"]


def test_failed_refresh_keeps_the_open_crop_and_scale(media_task, live_page):
    page, pw = live_page
    _, _, plan, review = media_task
    page.goto(review, wait_until="networkidle")
    page.get_by_role("tab", name="内容校对", exact=True).click()
    page.get_by_role("tab", name="文章封面").click()
    target = plan + "/cover-candidates"
    held = []
    page.route(target, lambda route: held.append(route), times=1)
    paragraph(page).first.fill(EDIT)
    with page.expect_request(target):
        blur(page)
    page.get_by_role("button", name="调整封面显示区").click()
    crop = page.get_by_role("dialog", name="调整封面显示区")
    scale = crop.get_by_role("slider")
    scale.fill("2")
    with page.expect_response(target):
        unavailable(held[0])
    pw.expect(crop).to_be_visible()
    pw.expect(scale).to_have_value("2")
    page.keyboard.press("Escape")
    pw.expect(page.get_by_role("button", name="重新加载封面")).to_be_visible()


@pytest.mark.parametrize("panel", PANELS, ids=["cover", "images"])
def test_first_successful_read_on_return_is_not_a_new_candidate(media_task, live_page, panel):
    page, pw = live_page
    _, _, plan, review = media_task
    endpoint, tab, card = PANELS[panel]
    target = plan + "/" + endpoint
    page.route(target, unavailable, times=1)
    page.goto(review, wait_until="networkidle")
    page.get_by_role("tab", name=tab).click()
    pw.expect(page.get_by_role("button", name="重新加载" + panel)).to_be_enabled()
    with page.expect_response(target):
        return_to(page)
    pw.expect(page.locator(card)).to_be_visible()
    pw.expect(page.locator(NOTICE)).to_have_count(0)
    pw.expect(page.get_by_role("dialog")).to_have_count(0)
