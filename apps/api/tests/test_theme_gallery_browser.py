"""Read public samples through the real Workbench, with an empty temporary library."""

import re

import pytest

from test_backup_catalog import isolated_app  # noqa: F401
from test_settings_backups_browser import settings_page  # noqa: F401


ARTICLE = "[data-gallery-production-article]"
EMPHASIS = '[data-content-role="inline-emphasis"]'


def _open_gallery(page):
    page.goto("/", wait_until="networkidle")
    page.get_by_role("link", name="主题样本册", exact=True).click()
    page.wait_for_url("**/theme-gallery")
    return page.get_by_role("region", name="官方视觉主题").get_by_role("article")


@pytest.mark.parametrize("width", (1360, 375))
def test_compare_across_groups_and_return_from_detail_read_only(settings_page, width):
    page, pw, _ = settings_page
    page.set_viewport_size({"width": width, "height": 812})
    requests = []
    page.on("request", lambda request: requests.append(request))
    cards = _open_gallery(page)
    pw.expect(cards).to_have_count(26)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    group = page.get_by_role("button", name="生活手帐", exact=True)
    styles = {}
    for label in ("轻盈阅读", "温暖人文"):
        card = cards.filter(has=page.get_by_role("heading", name=label, exact=True))
        sample = card.frame_locator("iframe")
        pw.expect(sample.locator('[data-heading-level="2"]')).to_contain_text("先看内容，再选择表达")
        mark = sample.locator(EMPHASIS)
        pw.expect(mark).to_have_text("装饰只服务于重点")
        styles[label] = mark.get_attribute("style")
        if label == "轻盈阅读":
            card.get_by_role("button", name="轻盈阅读加入对比").press("Enter")
            group.click()
            pw.expect(cards).to_have_count(2)
    assert styles["轻盈阅读"] != styles["温暖人文"]
    assert any(r.url.endswith("/theme-card-specimens?variant=gallery") for r in requests)
    assert not any("/theme-gallery?theme_id=" in r.url for r in requests)
    compare = page.get_by_role("button", name="温暖人文与轻盈阅读对比")
    compare.press("Enter")
    dialog = page.get_by_role("dialog", name="同稿对比")
    pw.expect(dialog).to_be_visible()
    assert dialog.evaluate("d => d.scrollWidth <= d.clientWidth && d.getBoundingClientRect().right <= innerWidth")
    pw.expect(dialog.get_by_role("button", name=re.compile("采用|撤回|换用"))).to_have_count(0)
    if width == 1360:
        pw.expect(dialog.get_by_role("checkbox", name="同步滚动")).to_be_checked()
    paragraphs = []
    for label, style in styles.items():
        if width == 375:
            dialog.get_by_role("button", name=label, exact=True).click()
            pw.expect(dialog.locator(f"{ARTICLE}:visible")).to_have_count(1)
        sample = dialog.get_by_role("region", name=f"{label}样张").locator(ARTICLE)
        pw.expect(sample.locator("h1")).to_have_text("给好内容留一点呼吸的空间")
        pw.expect(sample.locator(EMPHASIS).first).to_have_attribute("style", style)
        paragraphs.append(sample.locator('[data-editor-block-type="paragraph"]').all_text_contents())
    assert paragraphs[0] and paragraphs[0] == paragraphs[1]
    if width == 1360:
        # Sticker headings carry the article block type on the wrapper, not
        # necessarily a data-heading-level on that same DOM element.
        dialog.get_by_label("右侧主题").select_option("cinematic_story")
        sticker = dialog.get_by_role("region", name="电影叙事样张")
        pw.expect(sticker.locator(ARTICLE)).to_be_visible()
        dialog.get_by_role("button", name="章节", exact=True).click()
        first_heading = sticker.locator('main > [data-editor-block-type="heading"]').first
        pw.expect(first_heading).to_be_in_viewport()
        assert abs(first_heading.bounding_box()["y"] - sticker.bounding_box()["y"]) < 16
    page.keyboard.press("Escape")
    pw.expect(dialog).to_be_hidden()
    pw.expect(compare).to_be_focused()

    cards.filter(has=compare).get_by_role("link").click()
    pw.expect(page.get_by_role("heading", name="温暖人文", exact=True)).to_be_visible()
    pw.expect(page.locator(ARTICLE)).to_be_visible()
    page.get_by_role("button", name="主题部件库").click()
    pw.expect(page.locator("#foundation-paragraph").locator(EMPHASIS)).to_have_attribute("style", styles["温暖人文"])
    page.locator("summary").filter(has_text="部件索引").click()
    index = page.get_by_role("navigation", name="全部部件索引")
    index.locator('a[href="#foundation-paragraph"]').click()
    pw.expect(page.locator("#foundation-paragraph")).to_be_in_viewport()
    index.locator('a[href^="#component-"]').first.click()
    pw.expect(page.locator("article[id^='component-']").first).to_be_in_viewport()
    page.get_by_role("link", name="继续浏览其他主题").click()
    pw.expect(group).to_have_attribute("aria-pressed", "true")
    pw.expect(compare).to_be_visible()
    # A restored label alone does not mean the returned card's sample loaded.
    restored = cards.filter(has=compare).frame_locator("iframe")
    pw.expect(restored.locator(EMPHASIS)).to_have_attribute("style", styles["温暖人文"])
    assert not [(r.method, r.url) for r in requests if r.method not in {"GET", "HEAD"}]


def test_reduced_motion_switch_shows_only_the_selected_quote_on_first_frame(settings_page):
    page, pw, _ = settings_page
    page.set_viewport_size({"width": 375, "height": 812})
    page.emulate_media(reduced_motion="reduce")
    _open_gallery(page)
    page.get_by_role("button", name="轻盈阅读加入对比").click()
    page.get_by_role("button", name="靛蓝布标与轻盈阅读对比").click()
    dialog = page.get_by_role("dialog", name="同稿对比")
    pw.expect(dialog.locator(ARTICLE)).to_have_count(2)
    dialog.get_by_role("button", name="引用", exact=True).click()
    for label in ("靛蓝布标", "轻盈阅读"):
        # Retrying visibility assertions would miss the old page flashing over the new one.
        visible = dialog.get_by_role("button", name=label, exact=True).evaluate("""button => {
            const quotes = button.closest('dialog').querySelectorAll('main > [data-editor-block-type="quote"]');
            button.click();
            return new Promise(resolve => requestAnimationFrame(() => resolve(
                Array.from(quotes).filter(q => getComputedStyle(q).visibility === 'visible')
                    .map(q => q.closest('[role="region"]').getAttribute('aria-label'))
            )));
        }""")
        assert visible == [f"{label}样张"]
        sample = dialog.get_by_role("region", name=f"{label}样张")
        pw.expect(sample.locator('main > [data-editor-block-type="quote"]').first).to_be_in_viewport()


def test_retry_failed_side_keeps_the_other_sample(settings_page):
    page, pw, _ = settings_page
    reads = []
    page.on("request", lambda r: reads.append(r.url) if "/theme-gallery?theme_id=" in r.url else None)
    page.route("**/theme-gallery?theme_id=warm_humanist", lambda r: r.fulfill(status=503), times=1)
    _open_gallery(page)
    page.get_by_role("button", name="轻盈阅读加入对比").click()
    page.get_by_role("button", name="温暖人文与轻盈阅读对比").click()
    dialog = page.get_by_role("dialog", name="同稿对比")
    pw.expect(dialog.get_by_role("region", name="轻盈阅读样张").locator(ARTICLE)).to_be_visible()
    retry = dialog.get_by_role("button", name="重新加载样张")
    pw.expect(retry).to_be_visible()
    reads.clear()
    retry.click()
    pw.expect(dialog.locator(ARTICLE)).to_have_count(2)
    assert len(reads) == 1 and reads[0].endswith("theme_id=warm_humanist")
