"""Browser acceptance against a local development workbench; release data and clipboard are simulated."""

import argparse
import json
import re
from urllib.parse import urlsplit
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright


API = "/api/v1/settings/software-update"
RELEASE = "https://github.com/zhouke0929/wechat-visual-director/releases/tag/v"
AVAILABLE = re.compile("有新版本可用")
UPDATE = re.compile("软件更新")
CLIPBOARD = """
Object.defineProperty(navigator, "clipboard", { configurable: true, value: {
  writeText: async text => {
    if (window.copyDenied) throw new Error("simulated denial");
    window.copiedText = text;
  }
}});
document.execCommand = action => {
  if (action !== "copy" || !window.allowCopyFallback) return false;
  const field = document.activeElement;
  window.copiedText = field.value.slice(field.selectionStart, field.selectionEnd);
  return true;
};
"""


def check(origin: str, channel: str):
    parsed = urlsplit(origin)
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"} or parsed.path not in {"", "/"}:
        raise ValueError("--url must be a loopback workbench origin")
    origin = origin.rstrip("/")
    with urlopen(origin + "/health", timeout=4) as response:
        runtime = json.load(response)["runtime_identity"]
    assert runtime["mode"] != "installed" and runtime["install_root"] is None and runtime["task_count"] == 0, (
        "Use an empty, disposable development workbench"
    )
    mode = "slow"
    latest = "1.2.0"
    ignore_fails = True
    pending, reads, writes, unexpected, errors = [], [], [], [], []

    def status():
        return {"current_version": "1.1.0", "update": {"version": latest, "release_url": RELEASE + latest} if latest else None}

    def route_request(route):
        nonlocal latest
        req = route.request
        url = urlsplit(req.url)
        if (url.scheme, url.netloc) != (parsed.scheme, parsed.netloc):
            unexpected.append(req.url)
            return route.abort()
        if url.path == API and req.method == "GET":
            reads.append(req.url)
            if mode == "slow":
                pending.append(route)
                return
            if mode == "offline":
                return route.abort("internetdisconnected")
            return route.fulfill(json=status())
        if url.path == API + "/ignore" and req.method == "POST":
            writes.append((req.post_data_json, req.headers.get("x-settings-intent")))
            if ignore_fails:
                return route.fulfill(status=503, json={"detail": "simulated failure"})
            latest = None
            return route.fulfill(json=status())
        if req.method not in {"GET", "HEAD"} or "software-update" in url.path:
            unexpected.append(f"{req.method} {url.path}")
            return route.abort()
        return route.continue_()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=channel or None)
        context = browser.new_context(service_workers="block", viewport={"width": 1280, "height": 850})
        try:
            context.add_init_script(CLIPBOARD)
            context.route("**/*", route_request)
            context.on("weberror", lambda error: errors.append(str(error.error)))
            def on_dialog(dialog):
                errors.append("Unexpected dialog: " + dialog.type)
                dialog.dismiss()
            context.on("dialog", on_dialog)
            page = context.new_page()
            offer = page.get_by_role("region", name=UPDATE)
            badge = page.get_by_role("navigation").get_by_role("link", name=AVAILABLE)
            settings = page.get_by_role("navigation").get_by_role("link", name="本地设置", exact=True)
            settings_ready = page.get_by_role("heading", name="这台电脑准备做到哪一步？")
            page.goto(origin, wait_until="domcontentloaded")
            # Open settings while the probe is still unresolved: the regular
            # controls must not depend on an update request finishing.
            settings.click()
            expect(settings_ready).to_be_visible()
            expect(offer).to_have_count(0)
            assert len(pending) == 1, "Expected exactly one background probe"
            mode = "normal"
            pending.pop().fulfill(json=status())
            expect(offer).to_be_visible()
            expect(offer).to_contain_text("v1.2.0")
            expect(offer).to_contain_text("当前使用 v1.1.0")
            notes = offer.get_by_role("link", name="查看更新说明")
            expect(notes).to_have_attribute("href", RELEASE + latest)
            expect(notes).to_have_attribute("target", "_blank")
            assert "noopener" in notes.get_attribute("rel").split()

            copy = offer.get_by_role("button", name="复制升级指令")
            for width in (1280, 390):
                page.set_viewport_size({"width": width, "height": 820})
                expect(copy).to_be_visible()
                rect = copy.bounding_box()
                assert rect["x"] >= 0 and rect["x"] + rect["width"] <= width
            page.evaluate("window.copyDenied = true")
            copy.click()
            retry = offer.get_by_role("button", name="重试复制")
            expect(retry).to_be_visible()
            page.evaluate("window.copyDenied = false")
            retry.click()
            expect(offer.get_by_role("button", name="✓ 已复制")).to_be_visible()
            copied = page.evaluate("window.copiedText")
            assert "https://github.com/zhouke0929/wechat-visual-director/blob/main/INSTALL_FOR_AGENT.md" in copied and "升级" in copied
            assert "稳定版" in copied and "保留当前版本" in copied
            expect(copy).to_be_visible()
            page.evaluate("Object.assign(window, {copyDenied:true, allowCopyFallback:true, copiedText:null})")
            copy.click()
            expect(offer.get_by_role("button", name="✓ 已复制")).to_be_visible()
            assert page.evaluate("window.copiedText") == copied
            expect(copy).to_be_visible()
            assert not writes, "Copying should not change settings or install anything"

            page.get_by_role("link", name="视觉主编首页").click()
            expect(badge).to_be_visible()
            badge.click()
            expect(offer).to_be_visible()
            assert len(reads) == 1, "In-workbench navigation should reuse the existing probe"
            other = context.new_page()
            other.goto(origin, wait_until="networkidle")
            other_badge = other.get_by_role("navigation").get_by_role("link", name=AVAILABLE)
            expect(other_badge).to_be_visible()
            offer.get_by_role("button", name="忽略此版本").click()
            retry_ignore = offer.get_by_role("button", name="重试忽略")
            expect(retry_ignore).to_be_visible()
            expect(other_badge).to_be_visible()
            ignore_fails = False
            retry_ignore.click()
            expect(offer).to_have_count(0)
            expect(other_badge).to_have_count(0)
            assert writes == [({"version": "1.2.0"}, "local-operator")] * 2, writes
            other.close()
            for check_mode in ("normal", "offline"):
                mode = check_mode
                before = len(reads)
                page.reload(wait_until="networkidle")
                assert len(reads) == before + 1
                expect(settings_ready).to_be_visible()
                expect(offer).to_have_count(0)
                expect(page.get_by_text(re.compile("正在检查更新|已是最新版本|检查更新失败"))).to_have_count(0)
                page.get_by_role("link", name="视觉主编首页").click()
                expect(settings).to_be_visible()
                expect(badge).to_have_count(0)
                settings.click()
            mode, latest = "normal", "1.3.0"
            page.reload(wait_until="networkidle")
            expect(offer).to_contain_text("v1.3.0")
            assert not unexpected and not errors, (unexpected, errors)
        finally:
            context.close()
            browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True, help="Loopback workbench origin (use a disposable acceptance environment)")
    parser.add_argument("--channel", default="", help="Browser channel, e.g. msedge (default: Playwright Chromium)")
    args = parser.parse_args()
    check(args.url, args.channel)
    print("PASS: quiet pending/offline/no-update, navigation badge, release link, copy/retry, responsive actions, ignore/retry, cross-tab and next version")
