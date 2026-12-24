"""Window switches with the caret in a preview differ from clicks within the desk."""

from pathlib import Path

import httpx

from test_editor_return_browser import NOTICE
from test_image_source_binding import article, returned
from test_inline_blur_browser import blur_task, live_page  # noqa: F401 - isolated app and browser
from test_inline_integrity_browser import paragraph


def test_frame_focus_returns_to_new_image_with_no_top_level_focus(blur_task, live_page):
    page, pw = live_page
    base = blur_task[0]
    browser = None
    try:
        # Full Playwright Chromium supports genuine app focus transitions. Shell-only
        # installs keep every page focused, so replay the frame-only event pair there.
        chromium = page.context.browser.browser_type
        if Path(chromium.executable_path).is_file():
            browser = chromium.launch(channel="chromium", headless=True)
            page = browser.new_context(viewport=page.viewport_size).new_page()
            page.context.new_cdp_session(page).send("Emulation.setFocusEmulationEnabled", {"enabled": False})
        with httpx.Client(base_url=base, trust_env=False) as agent:
            url, plan = article(agent)
            page.goto(base + agent.get(url).json()["review_path"], wait_until="networkidle")
            page.get_by_role("tab", name="内容校对", exact=True).click()
            field = paragraph(page).first
            field.click()
            pw.expect(field).to_be_focused()
            page.evaluate("""() => {
                window.outerEvents = [];
                window.addEventListener('focus', () => outerEvents.push('focus'));
                document.addEventListener('visibilitychange', () => outerEvents.push('visibility'));
            }""")
            if browser:
                peer = page.context.new_page()
                peer.bring_to_front()
                page.wait_for_function("!document.hasFocus()")
            else:
                page.evaluate("""() => {
                    Object.defineProperty(document, 'hasFocus', {configurable:true, value: () => false});
                    document.querySelector('iframe.preview-frame').contentWindow.dispatchEvent(new FocusEvent('blur'));
                    delete document.hasFocus;
                }""")
            request, = agent.get(plan + "/host-image-context").json()["requests"]
            returned(agent, plan, request).raise_for_status()
            if browser:
                page.bring_to_front()
                page.wait_for_function("document.hasFocus()")
            else:
                field.evaluate("() => window.dispatchEvent(new FocusEvent('focus'))")
            assert page.evaluate("window.outerEvents") == []
            pw.expect(page.locator(NOTICE).get_by_role("button", name="查看配图")).to_be_visible()
            pw.expect(field).to_be_focused()
    finally:
        if browser:
            browser.close()


def test_clicks_between_preview_and_controls_do_not_refresh(blur_task, live_page):
    page, pw = live_page
    base, task, _ = blur_task
    reads = []
    page.on("request", lambda req: reads.append(req.url)
            if req.url.startswith(base + task) and req.method == "GET" else None)
    field = paragraph(page)
    field.click()
    pw.expect(field).to_be_focused()
    page.wait_for_timeout(250)  # Past the return debounce, before leaving the frame.
    page.locator(".preview-simulation-note").click()
    pw.expect(field).not_to_be_focused()
    page.wait_for_timeout(250)
    assert not reads
