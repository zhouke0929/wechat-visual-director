"""Capture the real workbench using public fixtures and a fresh isolated database.

Requires the API dependencies, Playwright, Edge, and the built apps/web/dist.
No model calls, real credentials, publishing, or existing tasks are used.
"""
from __future__ import annotations

import argparse
import functools
import json
import os
import socket
import sys
import threading
import time
import uuid
from pathlib import Path
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]


def capture_showcase(browser):
    """Photograph the published site's source, with its real chapters and data."""
    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass
    with ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=str(ROOT / "site"))) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}/"
        context = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=2, reduced_motion="reduce")
        try:
            context.route("**/*", lambda r: r.continue_() if r.request.url.startswith(base) else r.abort())
            page = context.new_page()
            for fragment, selector, ready, name in [
                ("#cases", ".layout-demo", "#cases .edition-preview", "articles"),
                ("?theme=pixel_live#themes", "#themes .sheet-section", '#themeLive[aria-busy="false"]', "themes"),
            ]:
                page.goto(base + fragment, wait_until="networkidle")
                page.locator(ready).last.wait_for(state="visible")
                page.evaluate("document.fonts.ready")
                if name == "articles":
                    page.wait_for_function("""() => {
                        const cards = [...document.querySelectorAll('#cases .edition')];
                        return cards.length === 3 && cards.every(card =>
                            card.querySelector('.edition-preview')?.shadowRoot &&
                            getComputedStyle(card).visibility === 'visible' &&
                            getComputedStyle(card).opacity === '1' &&
                            !card.getAnimations().some(a => a.animationName === 'edition-arrive'));
                    }""")
                    page.locator("#cases .edition-preview img").evaluate_all(
                        "images => Promise.all(images.map(img => img.decode()))")
                else:
                    panel = page.locator(selector).bounding_box()
                    content = page.locator(".theme-live").bounding_box()
                    assert content["x"] - panel["x"] >= 32, "Include the chapter's left margin"
                page.locator(selector).screenshot(path=str(ROOT / f"docs/assets/readme/product-showcase-{name}.png"))
        finally:
            context.close()
            server.shutdown()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workbench-only", action="store_true", help="Keep existing website screenshots.")
    args = parser.parse_args()
    runtime = ROOT / ".visual-director-test-runtime" / f"readme-capture-{uuid.uuid4().hex[:8]}"
    runtime.mkdir(parents=True)
    # Only this short-lived process is changed; never load the user's env file.
    for key in list(os.environ):
        if key.startswith(("VISUAL_DIRECTOR_", "WECHAT_", "IMAGE_", "AGNES_", "GEMINI_")):
            del os.environ[key]
    os.environ.update({
        "VISUAL_DIRECTOR_PROJECT_ROOT": str(ROOT),
        "VISUAL_DIRECTOR_ENV_FILE": str(runtime / "unused.env"),
        "VISUAL_DIRECTOR_DB": str(runtime / "public-demo.db"),
        "VISUAL_DIRECTOR_IMAGE_PROVIDER": "manual",
    })
    sys.path.insert(0, str(ROOT / "apps/api/src"))
    from fastapi.testclient import TestClient
    from playwright.sync_api import expect, sync_playwright
    import uvicorn
    from visual_director.main import app

    def checked(response):
        response.raise_for_status()
        return response.json()

    with TestClient(app) as api:
        sample = ROOT / "samples/showcase/01-campus-project-portfolio.md"
        brief = json.loads((ROOT / "samples/showcase/brief-01-campus-project-portfolio.json").read_text(encoding="utf-8"))
        for intent in brief["image_intents"]:
            intent["forbidden_elements"] = list(dict.fromkeys(["text_in_model_image", *intent["forbidden_elements"]]))[:6]
        task = checked(api.post("/api/v1/article-tasks", files={"markdown_file": (sample.name, sample.read_bytes(), "text/markdown")}))["task"]
        task_path = f'/api/v1/article-tasks/{task["id"]}'
        brief["source_binding"] = checked(api.get(task_path + "/editorial-brief/context"))["context"]["source_binding"]
        checked(api.post(task_path + "/generate-plans", json={"mode": "start", "expected_task_version": task["version"], "planner": "host_agent", "editorial_brief": brief, "host_model": "public_showcase_fixture"}))
        task = checked(api.get(task_path))["task"]
        plan = checked(api.get(task_path + "/plans"))["plans"][0]
        plan_path = task_path + f'/plans/{plan["id"]}'
        if plan["visual_system"] != "youth_campus":
            checked(api.patch(plan_path + "/theme", json={"visual_system": "youth_campus", "expected_plan_revision": plan["revision"]}))
            task = checked(api.get(task_path))["task"]
        checked(api.post(plan_path + "/select", json={"plan_id": plan["id"], "expected_task_version": task["version"]}))
        slots = checked(api.get(plan_path + "/image-slots"))["items"]
        images = {"16:9": "campus-portfolio-steps.webp", "4:3": "campus-portfolio-scene.webp"}
        assert len(slots) == 2, "Public fixture should retain its two curated images"
        for slot in slots:
            asset = ROOT / "site/assets/generated" / images[slot["aspect_ratio"]]
            checked(api.post(plan_path + f'/image-slots/{slot["image_slot_id"]}/replace', data={"expected_image_revision": str(slot["state"]["image_revision"])}, files={"image_file": (asset.name, asset.read_bytes(), "image/webp")}))

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    base = f"http://127.0.0.1:{sock.getsockname()[1]}"
    server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
    thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    thread.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(.05)
        assert server.started
        with sync_playwright() as p:
            # Edge can size sandboxed card frames at half their CSS width if
            # the emulated page and the browser process use different scales.
            browser = p.chromium.launch(headless=True, channel="msedge", args=["--force-device-scale-factor=2"])
            context = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=2, reduced_motion="reduce")
            # The screenshot may access only this isolated loopback service.
            context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(base + "/") else route.abort())
            context.route("**/api/v1/settings/software-update", lambda route: route.abort())
            page = context.new_page()
            page.goto(base + f'/tasks/{task["id"]}', wait_until="networkidle")
            page.get_by_role("tab", name="内容校对", exact=True).click()
            preview = page.frame_locator("iframe.preview-frame")
            expect(preview.get_by_role("textbox").first).to_be_editable()
            expect(page.locator(".preview-editing-note")).to_be_visible()
            page.get_by_role("tab", name="主题选择", exact=False).click()
            card = page.locator("#workbench-theme-picker iframe").first
            expect(card).to_be_visible()
            body = card.content_frame.locator("body")
            expect(body).not_to_be_empty()
            assert abs(card.evaluate("el => el.clientWidth") - body.evaluate("() => innerWidth")) <= 1, (
                "The theme sample is clipped; check the browser device scale."
            )
            page.screenshot(path=str(ROOT / "docs/assets/readme/article-review.png"))
            page.get_by_role("tab", name="配图审核", exact=False).click()
            page.get_by_role("tab", name="手机预览", exact=True).click()
            expect(preview.locator("html")).to_have_attribute("data-workbench-preview-mode", "mobile")
            expect(preview.locator('[contenteditable="true"]')).to_have_count(0)
            expect(page.locator(".preview-editing-note")).to_have_count(0)
            expect(page.locator(".mobile-device-shell")).to_be_in_viewport(ratio=0.99)
            expect(preview.locator("main")).to_be_visible()
            page.locator("img:visible").evaluate_all("images => Promise.all(images.map(img => img.decode()))")
            page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
            page.screenshot(path=str(ROOT / "docs/assets/readme/article-mobile-review.png"))
            context.close()
            if not args.workbench_only:
                capture_showcase(browser)
            browser.close()
        print(f"Captured real workbench: {runtime.name}")
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()


if __name__ == "__main__":
    main()
