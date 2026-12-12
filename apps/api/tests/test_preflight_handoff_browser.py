"""A reviewed article opens in the editor; actual missing assets have working destinations."""
import json
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from fastapi.testclient import TestClient

from test_api_workflow import _png_bytes
from visual_director.image_provider import ManualImageProvider
from visual_director.main import create_app


def test_no_chapter_handoff_and_two_missing_source_images(tmp_path, monkeypatch):
    pw = pytest.importorskip("playwright.sync_api")
    dist = Path(__file__).resolve().parents[3] / "apps/web/dist"
    if not (dist / "index.html").is_file():
        pytest.skip("Build the workbench before browser integration")
    monkeypatch.setenv("VISUAL_DIRECTOR_WEB_DIST", str(dist))
    monkeypatch.setenv("VISUAL_DIRECTOR_ENV_FILE", str(tmp_path / "isolated.env"))
    for key in ("WECHAT_APP_ID", "WECHAT_APP_SECRET"):
        monkeypatch.delenv(key, raising=False)
    app = create_app(str(tmp_path / "handoff.db"), image_provider=ManualImageProvider())
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    try:
        with TestClient(app) as client:
            md = "# 窗边的观察\n\n观察一。\n\n![清晨](./morning.png)\n\n观察二。\n\n![午后](./noon.png)"
            created = client.post("/api/v1/article-tasks", files={"markdown_file": ("test.md", md.encode(), "text/markdown")})
            task = created.json()["task"]
            url = "/api/v1/article-tasks/" + task["id"]
            template = dist.parents[2] / "samples/showcase/brief-01-campus-project-portfolio.json"
            brief = json.loads(template.read_text(encoding="utf-8"))
            brief.update(sections=[], image_intents=[])
            context = client.get(url + "/editorial-brief/context").json()["context"]
            brief["article"]["article_type"] = context["planner_input"]["requested_article_type"]
            brief["source_binding"] = context["source_binding"]
            submit = client.post(url + "/generate-plans", json={
                "mode": "start", "expected_task_version": task["version"], "editorial_brief": brief,
            })
            assert submit.status_code == 202, submit.text
            thread.start()
            deadline = time.monotonic() + 15
            while not server.started:
                assert thread.is_alive() and time.monotonic() < deadline
                time.sleep(0.05)
            port = server.servers[0].sockets[0].getsockname()[1]
            with pw.sync_playwright() as runner:
                try:
                    browser = runner.chromium.launch(headless=True)
                except pw.Error as exc:
                    pytest.skip(f"Chromium unavailable: {exc}")
                try:
                    page = browser.new_page(viewport={"width": 1440, "height": 960})
                    page.goto(f"http://127.0.0.1:{port}/tasks/{task['id']}", wait_until="networkidle")
                    tabs = page.get_by_role("tablist", name="切换编辑内容")
                    pw.expect(tabs).to_be_visible()
                    pw.expect(page.get_by_text("确认按当前结构继续")).to_have_count(0)
                    pw.expect(page.locator(".preflight-dossier")).to_have_count(0)
                    disclosure = page.get_by_label("展开发布详情")
                    disclosure.click()
                    page.get_by_role("button", name="去导入原图").click()
                    pending = page.get_by_role("region", name="待导入的原稿图片")
                    uploads = pending.locator('input[type="file"]')
                    pw.expect(uploads).to_have_count(2)
                    full_plan, = client.get(url + "/plans").json()["plans"]
                    def copy_body():
                        return client.get(url + "/clipboard", params={
                            "plan_id": full_plan["id"], "plan_revision": full_plan["revision"], "content_revision": 0,
                        }, headers={"X-Local-Intent": "local-operator"})
                    incomplete = copy_body()
                    assert incomplete.status_code == 409, incomplete.text
                    assert [b["code"] for b in incomplete.json()["error"]["details"]["blockers"]].count("source_image_not_controlled") == 2
                    for index, filename in enumerate(("morning.png", "noon.png")):
                        with page.expect_response(lambda r: r.url.endswith("/replace-asset") and r.request.method == "POST") as upload:
                            uploads.first.set_input_files({"name": filename, "mimeType": "image/png", "buffer": _png_bytes()})
                        assert upload.value.status == 200
                        pw.expect(uploads).to_have_count(1 - index)
                        pw.expect(tabs, f"The article should remain open after importing {filename}").to_be_visible()
                    assert copy_body().status_code == 200  # No cover selected; both originals are present.
                    assert [b["code"] for b in client.get(url + "/publication-readiness").json()["blockers"]] == ["cover_asset_not_controlled"]
                    disclosure.click()
                    page.get_by_role("button", name="去选封面").click()
                    pw.expect(tabs.get_by_role("tab", selected=True)).to_contain_text("封面")
                    assert client.get(url + "/publication-revisions").json()["items"] == []
                finally:
                    browser.close()
    finally:
        server.should_exit = True
        if thread.is_alive():
            thread.join(timeout=10)
        app.state.repository.connection.close()
