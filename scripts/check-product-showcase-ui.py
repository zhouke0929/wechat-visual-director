"""Render the public gallery with local assets; no workbench or private data.

Requires Playwright and a Chromium browser. Example:
python scripts/check-product-showcase-ui.py --channel msedge --artifacts tmp/showcase
Use --url only to verify an already running/deployed public showcase.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlparse

from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"
LOCAL_URL = "http://127.0.0.1:8765/"
FEATURED_THEME = "pixel_live"


def open_chapter(page, chapter):
    """Navigate through the site: stacked desktop sheets start hidden."""
    page.locator(".chapter-trigger").click()
    page.locator(f'.section-nav a[href="#{chapter}"]').click()
    page.locator(f"#{chapter} > .sheet-pin").wait_for()


def capture_readme_editions(context, gallery_page, output):
    """Fill the dedicated README sheet from the same three complete articles."""
    brand = gallery_page.evaluate("""() => {
        const style = getComputedStyle(document.documentElement);
        return Object.fromEntries(['--paper','--ink','--muted','--line','--sans','--accent'].map(name => [name, style.getPropertyValue(name).trim()]));
    }""")
    editions = []
    source = context.new_page()
    for card in gallery_page.locator(".edition[href]").all():
        source.goto(card.evaluate("el => el.href"), wait_until="networkidle")
        excerpt = source.locator(".wechat-document").evaluate("""el => {
            const heading = el.querySelector('[data-content-role="article-metadata-preview"]').cloneNode(true);
            for (const img of heading.querySelectorAll("img")) img.src = new URL(img.getAttribute("src"), document.baseURI).href;
            const style = getComputedStyle(el.querySelector('h1'));
            return {
                heading: heading.outerHTML, headingFont: style.fontFamily, accent: style.color,
                intro: el.querySelector(':scope > main > p').outerHTML,
                image: el.querySelector('#image-slot-001 img').src,
            };
        }""")
        editions.append({
            **excerpt,
            "label": card.locator(".edition-caption strong").inner_text(),
            "description": card.locator(".edition-caption span").inner_text(),
        })
    source.close()
    sheet = context.new_page()
    sheet.set_viewport_size({"width": 1440, "height": 1100})
    sheet.set_content((ROOT / "scripts/readme-assets/editions.html").read_text(encoding="utf-8"))
    sheet.evaluate("tokens => Object.entries(tokens).forEach(([name,value]) => { if (value) document.documentElement.style.setProperty(name,value); })", brand)
    sheet.evaluate("""items => {
        document.querySelector('.sheet > header > p').textContent = items.map(i => i.label).join(" · ");
        const container = document.querySelector('.editions');
        items.forEach((item, index) => {
            const card = document.createElement('article');
            card.className = 'edition';
            card.style.setProperty('--accent', item.accent);
            card.innerHTML = `<div class="edition-label"><span>${item.label}</span><b>0${index + 1}</b></div>
                <div class="excerpt"><div class="article-heading">${item.heading}</div><div class="intro">${item.intro}</div></div>
                <img class="art" src="${item.image}" alt="${item.description}">
                <div class="edition-footer"><span>${item.description}</span><b>↗</b></div>`;
            card.querySelector('.article-heading').style.fontFamily = item.headingFont;
            container.append(card);
        });
    }""", editions)
    sheet.wait_for_load_state("networkidle")
    sheet.evaluate("document.fonts.ready")
    sheet.locator(".edition img").evaluate_all("els => Promise.all(els.map(el => el.decode()))")
    assert sheet.locator(".edition").evaluate_all("cards => cards.length === 3 && cards.every(c => getComputedStyle(c).opacity === '1')")
    assert sheet.locator(".article-heading h1").count() == 3
    geometry = sheet.locator(".edition").evaluate_all("""cards => cards.map(card => {
        const intro = card.querySelector('.intro').getBoundingClientRect();
        const art = card.querySelector('.art').getBoundingClientRect();
        const heading = card.querySelector('.article-heading').getBoundingClientRect();
        return {gap: art.top - intro.bottom, left: art.left - heading.left, right: art.right - heading.right, imageTop: art.top};
    })""")
    assert all(item["gap"] >= 20 and abs(item["left"]) < 1 and abs(item["right"]) < 1 for item in geometry), geometry
    assert max(item["imageTop"] for item in geometry) - min(item["imageTop"] for item in geometry) < 1, geometry
    sheet.locator(".sheet").screenshot(path=str(output), animations="disabled")
    sheet.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--channel", default="msedge")
    parser.add_argument("--url")
    parser.add_argument("--artifacts", type=Path)
    parser.add_argument("--refresh-promotional-assets", action="store_true", help="Refresh the public hero and theme screenshots after checking the gallery")
    parser.add_argument("--refresh-theme-image", action="store_true", help="Refresh only the README theme-gallery screenshot")
    args = parser.parse_args()
    if args.artifacts:
        args.artifacts.mkdir(parents=True, exist_ok=True)
    url = args.url or LOCAL_URL
    results = {"viewports": [], "themes": 0, "stable_switches": 0, "phone_checks": 0, "articles": 0,
               "copy": False, "manual_copy": False, "retry": False, "mobile_caption_shift_px": 0}

    def local_asset(route):
        path = urlparse(route.request.url).path.lstrip("/") or "index.html"
        asset = (SITE / path).resolve()
        if asset.is_relative_to(SITE) and asset.is_file():
            route.fulfill(path=str(asset))
        else:
            route.fulfill(status=404, body="Not found")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, channel=args.channel)

        def new_context(**kwargs):
            context = browser.new_context(reduced_motion="reduce", **kwargs)
            if not args.url:
                context.route(LOCAL_URL + "**", local_asset)
            return context

        # Render source text and vectors at high density, rather than upscaling
        # a low-resolution crop when GitHub expands the README image.
        context = new_context(
            permissions=["clipboard-read", "clipboard-write"],
            device_scale_factor=3 if args.refresh_promotional_assets or args.refresh_theme_image else 1,
        )
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(url, wait_until="networkidle")
        live = page.locator("#themeLive")
        choices = page.locator("#themeChoices button")
        picker = page.locator("#themeCatalog")
        picker.locator("option").first.wait_for(state="attached")
        assert page.locator("#themeStage").get_by_text("真实主题 · 静态样例", exact=True).count() == 0
        assert page.locator("#themeStage").get_by_text("屏幕内滚动阅读 ↓", exact=True).count() == 0
        assert page.get_by_role("button", name="查看完整样稿").count() == 0
        catalog = page.request.get(urljoin(url, "data/themes.json")).json()["themes"] if args.url else json.loads(
            (SITE / "data/themes.json").read_text(encoding="utf-8")
        )["themes"]
        expected = {theme["id"]: theme["label"] for theme in catalog}
        options = picker.locator("option").evaluate_all("options => options.map(o => [o.value, o.label])")
        assert len(options) == len(catalog) == len(expected) == 26 and dict(options) == expected
        featured = choices.evaluate_all("buttons => buttons.map(b => b.dataset.theme)")
        assert len(featured) == len(set(featured)) == 6 and set(featured) <= expected.keys()
        assert featured[0] == options[0][0] == FEATURED_THEME
        assert page.locator("#main > section").evaluate_all("sections => sections.map(s => s.id)") == [
            "top", "layout-demo", "themes", "custom-themes",
        ]
        cards = page.locator(".edition[href]")
        assert cards.count() == 3 and page.locator(".edition[target]").count() == 0
        for card in cards.all():
            assert card.locator(".edition-preview .preview-part").count() == 4
            assert card.locator(".edition-preview .article-bar").count() == 0
            assert card.locator(".edition-preview h3").count() == 1
        assert page.locator("#custom-themes[data-case-ready] #caseResults .wechat-document").count() == 1
        assert page.locator("#faq summary").count() == 0
        assert page.locator(".section-nav a").all_text_contents() == ["首页", "看排版", "试主题", "创作与上手"]
        assert page.evaluate("[...document.querySelectorAll('[id]')].map(e=>e.id).length === new Set([...document.querySelectorAll('[id]')].map(e=>e.id)).size")

        def check_phone():
            geometry = live.evaluate("""el => {
                const footer = document.querySelector('.phone-actions');
                el.scrollTop = el.scrollHeight;
                const article = el.querySelector('main');
                const last = article.lastElementChild || article;
                return {
                    fits: el.scrollWidth <= el.clientWidth,
                    height: el.clientHeight,
                    separated: el.getBoundingClientRect().bottom <= footer.getBoundingClientRect().top + 1,
                    endVisible: last.getBoundingClientRect().bottom <= el.getBoundingClientRect().bottom + 1,
                    reachedEnd: Math.abs(el.scrollHeight - el.scrollTop - el.clientHeight) <= 1,
                };
            }""")
            # Compact phones reserve room for controls; still show a full reading window.
            minimum = 250 if page.viewport_size["width"] <= 560 else 300
            assert geometry["fits"] and geometry["height"] >= minimum, geometry
            assert geometry["separated"] and geometry["endVisible"] and geometry["reachedEnd"], geometry
            results["phone_checks"] += 1

        def stage_geometry():
            # Desktop scrolling turns the deck. Compare the preview as seen in
            # the viewport; the following chapter stays at its document offset.
            return page.evaluate("""() => [
                '#themeStage', '.preview-shell', '#themeLive', '.phone-actions', '#custom-themes',
                '#stageThemeDescription',
            ].map(selector => {
                const rect = document.querySelector(selector).getBoundingClientRect();
                return [selector === '#custom-themes' ? rect.top + scrollY : rect.top, rect.height];
            })""")

        for width, height in ((360, 800), (390, 844), (768, 1024), (1024, 900), (1440, 1000), (1920, 1080)):
            page.set_viewport_size({"width": width, "height": height})
            open_chapter(page, "top")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"Overflow at {width}px"
            assert page.locator("#product-film").is_visible()
            assert page.locator("#product-film").get_attribute("href") == page.locator("#productFilm").get_attribute("src")
            assert page.locator(".site-nav [data-copy-install]").is_visible()
            page_height = page.evaluate("document.documentElement.scrollHeight")
            assert page_height < (7000 if width <= 560 else 5600 if width < 1000 else 4900), (width, page_height)
            results["viewports"].append({"width": width, "height": page_height})
            if args.artifacts and width in (390, 1440):
                page.screenshot(path=str(args.artifacts / f"hero-{width}.png"))
            open_chapter(page, "custom-themes")
            assert page.locator("#faq [data-copy-theme]").is_visible()
            assert page.locator("#faq [data-copy-install]").is_visible()
            assert page.locator(".case-reading-window").is_visible()
            if args.artifacts and width in (390, 1440):
                page.locator("#start").screenshot(path=str(args.artifacts / f"installation-{width}.png"))
            open_chapter(page, "themes")
            assert picker.is_visible() and picker.bounding_box()["height"] >= 36
            if width >= 900:
                assert choices.first.is_hidden()
                assert page.locator("#nextTheme").is_visible() and page.locator("#previousTheme").is_visible()
                page.locator("#nextTheme").click()
                assert picker.input_value() == featured[1]
                page.locator("#previousTheme").click()
                assert picker.input_value() == featured[0]
                controls = page.locator(".theme-live-controls").bounding_box()
                phone = page.locator(".preview-shell").bounding_box()
                assert controls["x"] + controls["width"] <= phone["x"]
                assert abs(controls["y"] + controls["height"]/2 - phone["y"] - phone["height"]/2) <= 30
            elif height > 800:
                for choice in choices.all():
                    assert choice.bounding_box()["height"] >= 44
                    choice.click()
                    assert picker.input_value() == choice.get_attribute("data-theme")
            else:
                assert choices.first.is_hidden()
            page.evaluate("document.fonts.ready")
            picker.select_option(options[-1][0])
            media = live.locator('img[alt*="植物插画"]').first.get_attribute("src")
            expected_geometry = stage_geometry()
            for theme_id, label in options:
                picker.select_option(theme_id)
                pressed = page.locator('#themeChoices [aria-pressed="true"]')
                assert pressed.count() == int(theme_id in featured)
                if theme_id in featured:
                    assert pressed.get_attribute("data-theme") == theme_id
                assert live.get_attribute("data-theme") == theme_id
                assert live.locator("[data-gallery-production-article] > main").count() == 1
                assert page.locator("#themeLiveLabel").inner_text() == page.locator("#stageThemeName").inner_text() == label
                assert "给好内容留一点呼吸的空间" in live.locator("[data-editor-title]").inner_text().replace("\u200b", "")
                assert live.locator('img[alt*="植物插画"]').first.get_attribute("src") == media
                assert live.locator("img").evaluate_all(
                    "imgs => Promise.all(imgs.map(img => img.decode())).then(() => true)"
                )
                actual_geometry = stage_geometry()
                # A centred, single-column sheet can gain/lose one line above the
                # phone. Report that displacement; no resizing or extra shift.
                caption_delta = actual_geometry[-1][1] - expected_geometry[-1][1]
                assert abs(caption_delta) <= (20 if width < 900 else 1), (width, label, caption_delta)
                for index, (actual, baseline) in enumerate(zip(actual_geometry[:-1], expected_geometry[:-1])):
                    delta = actual[0] - baseline[0]
                    shift = caption_delta / 2 if index < 4 and width < 900 else 0
                    assert abs(delta - shift) <= 1 and abs(actual[1] - baseline[1]) <= 1, (width, label, index, baseline, actual)
                if width < 900:
                    shift = abs(actual_geometry[0][0] - expected_geometry[0][0])
                    results["mobile_caption_shift_px"] = max(results["mobile_caption_shift_px"], round(shift, 2))
                assert live.evaluate("el => el.scrollTop === 0"), (width, label)
                check_phone()
                if abs(actual_geometry[0][0] - expected_geometry[0][0]) <= 1:
                    results["stable_switches"] += 1
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                if width == 1440:
                    results["themes"] += 1
            if args.artifacts and width in (360, 390, 1440):
                picker.select_option(FEATURED_THEME)
                page.locator(".themes").screenshot(path=str(args.artifacts / f"gallery-{width}.png"))

        page.set_viewport_size({"width": 1440, "height": 1000})
        open_chapter(page, "top")
        if args.refresh_promotional_assets:
            page.locator(".cover-story").screenshot(path=str(ROOT / "docs/assets/readme/product-showcase-hero.png"))
            capture_readme_editions(context, page, ROOT / "docs/assets/readme/product-showcase-articles.png")
        open_chapter(page, "themes")
        page.locator("#nextTheme").press("Enter")
        assert picker.input_value() == featured[1]
        page.locator("#previousTheme").press("Enter")
        assert choices.first.get_attribute("aria-pressed") == "true"
        assert live.get_attribute("data-theme") == FEATURED_THEME
        live.focus()
        live.press("PageDown")
        page.wait_for_function("document.querySelector('#themeLive').scrollTop > 0")
        if args.artifacts:
            page.locator(".preview-shell").screenshot(path=str(args.artifacts / "phone-scrolled.png"))
        deep_link = urljoin(url, "?" + urlencode({"theme": "ink_traces"}) + "#themes")
        page.goto(deep_link, wait_until="networkidle")
        page.locator('#themeLive[data-theme="ink_traces"]').wait_for()
        assert picker.input_value() == "ink_traces"
        assert page.locator('#themeChoices [aria-pressed="true"]').count() == 0
        assert page.locator(".theme-cover-extra").get_attribute("data-theme") == "ink_traces"
        page.goto(url + "#themes", wait_until="networkidle")
        picker.wait_for()
        assert picker.input_value() == FEATURED_THEME
        if args.artifacts:
            page.locator(".themes").screenshot(path=str(args.artifacts / "themes.png"))
        if args.refresh_promotional_assets or args.refresh_theme_image:
            assert page.locator(".theme-live").bounding_box()["x"] - page.locator(".themes").bounding_box()["x"] >= 32
            page.locator(".themes").screenshot(path=str(ROOT / "docs/assets/readme/product-showcase-themes.png"))

        copy = page.locator(".site-nav [data-copy-install]")
        before = copy.bounding_box()
        scroll_before = page.evaluate("scrollY")
        # Playwright's locator click attempts to centre the sticky header and
        # changes scrollY by half a viewport before sending the click.
        assert before and 0 <= before["y"] < page.viewport_size["height"]
        page.mouse.click(before["x"] + before["width"] / 2, before["y"] + before["height"] / 2)
        page.wait_for_function("document.querySelector('.site-nav [data-copy-install]').textContent.includes('已复制')")
        after = copy.bounding_box()
        assert before and after and abs(before["width"] - after["width"]) < 1
        assert abs(page.evaluate("scrollY") - scroll_before) < 1
        prompt = page.evaluate("navigator.clipboard.readText()")
        assert "main/INSTALL_FOR_AGENT.md" in prompt and "实际安装版本" in prompt
        assert "releases/download/v" not in prompt
        results["copy"] = True
        assert not errors, errors

        open_chapter(page, "layout-demo")
        for card in cards.all():
            card.click()
            reader = page.locator("#editionReader[open]")
            reader.locator(".wechat-document").wait_for()
            assert reader.locator("h3").first.inner_text() == card.locator(".edition-preview h3").inner_text()
            assert reader.locator("#editionReaderTheme").get_attribute("data-theme") == card.get_attribute("data-edition-theme")
            reader.locator("#editionReaderClose").click()
            assert reader.count() == 0

        article_page = context.new_page()
        article_page.on("pageerror", lambda error: errors.append(str(error)))
        for link in page.locator(".edition[href]").all():
            href = link.get_attribute("href")
            article_page.goto(urljoin(url, href), wait_until="networkidle")
            assert "405PX WECHAT PREVIEW" in article_page.locator(".article-bar").inner_text()
            for width in (360, 390, 405, 430, 768, 1440):
                article_page.set_viewport_size({"width": width, "height": 950})
                assert article_page.get_by_role("link", name="返回成稿展示").is_visible()
                assert article_page.locator(".article-brand img").evaluate("img => img.complete && img.naturalWidth > 0")
                assert article_page.locator(".article-bar").evaluate(
                    "el => getComputedStyle(el).backgroundColor === getComputedStyle(document.body).backgroundColor"
                )
                geometry = article_page.locator(".article-stage").bounding_box()
                assert abs(geometry["width"] - min(405, width)) <= 1, (href, width, geometry)
                assert article_page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (href, width)
                assert article_page.locator(".wechat-document").evaluate("el => getComputedStyle(el).paddingLeft === '24px'")
                if args.artifacts and width == 1440:
                    article_page.screenshot(path=str(args.artifacts / f"article-{Path(href).stem}.png"))
            assert article_page.locator(".article-stage img").evaluate_all("els => els.every(el => el.complete && el.naturalWidth > 0)")
            article_page.evaluate("window.scrollTo(0,document.documentElement.scrollHeight)")
            assert article_page.locator(".wechat-document main > p").last.evaluate("el => el.getBoundingClientRect().bottom <= innerHeight + 1")
            results["articles"] += 1
        article_page.set_viewport_size({"width": 390, "height": 844})
        article_page.get_by_role("link", name="返回成稿展示").click()
        article_page.wait_for_url("**/index.html#cases")
        assert article_page.locator(".edition").count() == 3
        assert not errors, errors
        context.close()

        fallback = new_context(viewport={"width": 390, "height": 844})
        fallback.add_init_script("Object.defineProperty(navigator, 'clipboard', {value:{writeText:async()=>{throw Error('denied')}}}); document.execCommand=()=>false;")
        failure_page = fallback.new_page()
        failure_page.goto(url, wait_until="networkidle")
        failure_page.locator(".site-nav [data-copy-install]").click()
        failure_page.locator("#installDialog[open]").wait_for()
        assert "main/INSTALL_FOR_AGENT.md" in failure_page.locator("#installPromptText").input_value()
        assert failure_page.locator("#promptHelpLink").is_visible()
        assert failure_page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        failure_page.keyboard.press("Escape")
        assert failure_page.locator("#installDialog").evaluate("el=>!el.open")
        failure_page.locator("[data-copy-theme]").click()
        failure_page.locator("#installDialog[open]").wait_for()
        assert "可复用的公众号主题" in failure_page.locator("#installPromptText").input_value()
        assert failure_page.locator("#promptHelpLink").is_hidden()
        results["manual_copy"] = True
        fallback.close()

        if not args.url:
            retry_context = new_context()
            attempts = 0
            def flaky_catalog(route):
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    route.fulfill(status=503, body="Unavailable")
                else:
                    route.fulfill(path=str(SITE / "data/themes.json"))
            retry_context.route("**/data/themes.json", flaky_catalog)
            retry_page = retry_context.new_page()
            retry_page.goto(url + "#themes", wait_until="networkidle")
            retry_page.locator(".theme-retry").click()
            retry_page.locator("#themeCatalog").wait_for()
            assert attempts == 2 and retry_page.locator("#themeCatalog option").count() == len(catalog)
            assert retry_page.locator("#themeLive").get_attribute("data-theme") == FEATURED_THEME
            results["retry"] = True
            retry_context.close()

        no_js = new_context(java_script_enabled=False)
        plain_page = no_js.new_page()
        plain_page.goto(url, wait_until="networkidle")
        assert plain_page.locator(".edition[href]").count() == 3
        assert plain_page.locator("a[href*='INSTALL_FOR_AGENT.md']").first.is_visible()
        assert plain_page.locator("#themeCaseArticle").is_visible()
        assert plain_page.locator("#product-film").is_visible()
        no_js.close()
        browser.close()
    if results["mobile_caption_shift_px"] > 1:
        print(f"Mobile preview shifts by up to {results['mobile_caption_shift_px']}px as theme descriptions wrap.",
              file=sys.stderr)
    print(json.dumps(results, ensure_ascii=False))


if __name__ == "__main__":
    main()
