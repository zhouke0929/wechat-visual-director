"""Pass the development frontend URL; every API request is served by a temporary TestClient."""
import os
import re
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright


def main():
    web = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:47189"
    api = Path(__file__).resolve().parents[2] / "api"
    sys.path[:0] = [str(api / "src"), str(api / "tests")]
    with TemporaryDirectory() as tmp:
        os.environ["VISUAL_DIRECTOR_DB"] = str(Path(tmp) / "test.db")
        os.environ["VISUAL_DIRECTOR_ENV_FILE"] = str(Path(tmp) / "unused.env")
        from test_api_workflow import _png_bytes
        from test_cover_concept_workflow import CASES, setup_article
        from visual_director.image_provider import MockImageProvider
        from visual_director.main import app

        # Advertise the API action, but produce all pixels locally.
        class LocalImageFixture(MockImageProvider):
            provider = "images_api"

        app.state.image_provider = LocalImageFixture()
        with closing(app.state.repository.connection), TestClient(app) as client, sync_playwright() as pw:
            url, plan_url, original = setup_article(client, CASES[0], with_concept=True)
            def plan():
                return client.get(plan_url).json()["plan"]

            # A real theme switch followed by a cover-only decision: this was the
            # sequence in which the theme button used to undo the wrong thing.
            previous_theme = plan()["visual_system"]
            switch = client.patch(plan_url + "/theme", json={
                "visual_system": "structured_grid", "expected_plan_revision": plan()["revision"],
            })
            assert switch.status_code == 200, switch.text
            latest = {**original, "scene": "一张揭开的白纸上，斜光照亮叶子的浮纹。"}
            changed = client.patch(plan_url + "/cover-concept", json={
                "cover_concept": latest, "expected_plan_revision": plan()["revision"],
            })
            assert changed.status_code == 200, changed.text
            stamp = plan()["cover_concept_revision"]
            covers = plan_url + "/cover-candidates"
            candidates = []
            for color in ((26, 87, 48), (16, 47, 90)):
                req, = client.get(plan_url + "/host-image-context?asset_type=cover").json()["requests"]
                result = client.post(covers + "/host-import", data={
                    k: req[k] for k in ("request_id", "expected_plan_revision", "expected_cover_candidate_count")
                }, files={"image_file": ("fixture.png", _png_bytes(color=color), "image/png")})
                assert result.status_code == 200, result.text
                candidates.append(result.json()["candidate"])
            selected = client.post(covers + "/" + candidates[0]["id"] + "/select", json={
                "expected_task_version": client.get(url).json()["task"]["version"],
            })
            assert selected.status_code == 200, selected.text
            original_cover = selected.json()["workspace"]["selected_cover"]
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page()
            page.on("pageerror", lambda error: print("Page error:", error))
            hold_next = False
            held = []
            cover_reads = []
            save_failure = None
            actions = []

            def serve(route):
                nonlocal hold_next
                request = route.request
                path = urlsplit(request.url).path
                if path == "/api/v1/settings/software-update":
                    return route.fulfill(json={"current_version": "test", "update": None})
                if path == url + "/content-editor" and request.method == "PATCH":
                    actions.append("save")
                    if save_failure:
                        return route.fulfill(status=save_failure, json={"error": {"message": "样例正文保存失败"}})
                if path == url and request.method == "GET":
                    actions.append("read-version")
                if path == covers + "/generate":
                    actions.append("generate")
                    assert request.post_data_json["expected_task_version"] == client.get(url).json()["task"]["version"]
                response = client.request(request.method, request.url.removeprefix(web), content=request.post_data_buffer,
                                          headers={"content-type": request.headers.get("content-type", "application/json")})
                kwargs = dict(status=response.status_code, body=response.content,
                              content_type=response.headers.get("content-type"))
                if path.endswith("/cover-candidates"):
                    cover_reads.append(response.json()["cover_source_status"])
                    if hold_next:
                        hold_next = False
                        held.append((route, kwargs))
                        return
                route.fulfill(**kwargs)

            page.route(re.compile("^" + re.escape(web) + r"/(?:api/|health$)"), serve)
            page.goto(web + "/tasks/" + url.rsplit("/", 1)[-1], wait_until="networkidle")
            frame = page.frame_locator(".preview-workspace iframe")
            editor = frame.locator('[data-workbench-inline-block-id="block-003"]')
            expect(editor).to_have_count(1)
            desk_tab = page.get_by_role("tab", name=re.compile("文章封面"))
            theme_tab = page.get_by_role("tab", name=re.compile("主题选择"))
            desk_tab.click()
            desk = page.get_by_role("region", name="封面规划与选择")
            notice = desk.get_by_text("正文有改动，可以看看封面是否还合适。", exact=True)
            cards = desk.get_by_role("article")
            generate = desk.get_by_role("button", name="用 API 生成", exact=True)
            first, second = (cards.filter(has=page.get_by_role("img", name=f"封面候选 {n}", exact=True))
                             for n in (1, 2))
            expect(first.get_by_role("button", name="已采用", exact=True)).to_be_disabled()
            expect(second.get_by_role("button", name="采用", exact=True)).to_be_enabled()
            expect(notice).to_have_count(0)
            expect(generate).to_be_enabled()
            expect(generate).to_have_attribute("aria-description", "根据文章内容和当前主题生成")
            theme_tab.click()
            initial_reads = len(cover_reads)
            is_patch = lambda r: r.url.endswith("/content-editor") and r.request.method == "PATCH"
            is_cover = lambda r: r.url.endswith("/cover-candidates")
            with page.expect_response(is_patch):
                editor.fill("斜光下的纸面没有留下痕迹。")
            assert len(cover_reads) == initial_reads, "hidden cover desk must not fetch on save"

            desk_tab.click()
            expect(notice).to_have_count(1)
            expect(notice).to_be_visible()
            assert cover_reads[-1] == "source_changed"
            expect(generate).to_be_enabled()
            expect(generate).to_have_attribute("aria-description", "根据当前标题和主题生成")
            expect(cards).to_have_count(2)
            expect(cards.get_by_text(re.compile("旧构思|依据原文已变|切换前的主题|正文有改动"))).to_have_count(0)
            expect(first.get_by_role("button", name="已采用", exact=True)).to_be_disabled()
            expect(second.get_by_role("button", name="采用", exact=True)).to_be_enabled()
            unchanged = client.get(covers).json()
            assert unchanged["selected_cover"] == original_cover
            assert [c["output_sha256"] for c in unchanged["candidates"]] == [c["output_sha256"] for c in candidates]

            # Keep the first GET for a restored quote in flight. The next edit invalidates it again.
            hold_next = True
            with page.expect_request(is_cover):
                editor.fill(CASES[0][0])
            expect(editor).to_be_focused()
            with page.expect_response(is_cover):
                editor.fill("换一张纸重做，这次留下了不同的纹路。")
            assert cover_reads[-2:] == ["current", "source_changed"] and len(held) == 1
            route, kwargs = held.pop()
            route.fulfill(**kwargs)
            page.wait_for_load_state("networkidle")
            expect(notice).to_be_visible()
            expect(editor).to_be_focused()
            assert len(cover_reads) == initial_reads + 3, "a cover-only refresh must not trigger a reload loop"

            with page.expect_response(lambda r: r.url.endswith(f"/{candidates[1]['id']}/select")) as picked:
                second.get_by_role("button", name="采用", exact=True).click()
            assert picked.value.ok, picked.value.text()
            adopted = picked.value.json()["workspace"]["selected_cover"]
            assert adopted["output_sha256"] != original_cover["output_sha256"]
            expect(second.get_by_role("button", name="已采用", exact=True)).to_be_disabled()
            expect(first.get_by_role("button", name="采用", exact=True)).to_be_enabled()
            expect(notice).to_have_count(1)

            theme_tab.click()
            theme_undo = page.get_by_role("button", name="回到上一版", exact=True)
            with page.expect_response(lambda r: r.url.endswith("/theme/undo") and r.request.method == "POST") as undone:
                theme_undo.click()
            assert undone.value.ok, undone.value.text()
            expect(page.locator("[data-current-theme]")).to_have_attribute("data-current-theme", previous_theme)
            after = plan()
            assert after["cover_concept"] == latest and after["cover_concept_revision"] == stamp
            desk_tab.click()
            expect(notice).to_be_visible()
            with page.expect_response(is_patch):
                editor.fill(CASES[0][0])
            expect(notice).to_have_count(0)
            expect(second.get_by_role("button", name="已采用", exact=True)).to_be_disabled()
            assert cover_reads[-1] == "current"
            assert client.get(covers).json()["selected_cover"]["output_sha256"] == adopted["output_sha256"]

            # Click from the edited iframe before the autosave debounce fires.
            # A failed save cannot spend an API call. A later deliberate click
            # uses the saved text and fresh task version exactly once.
            actions.clear()
            save_failure = 503
            editor.fill("斜光照过另一个样本，原先的纹路消失了。")
            generate.click()
            expect(page.get_by_text(re.compile("正文未保存，未生成封面"))).to_be_visible()
            assert actions and all(action == "save" for action in actions), actions

            actions.clear()
            save_failure = None
            with page.expect_response(lambda r: r.url.endswith("/cover-candidates/generate")) as made:
                generate.click()
            assert made.value.ok, made.value.text()
            assert actions == ["save", "read-version", "generate"], actions
            expect(cards).to_have_count(3)
            expect(generate).to_have_attribute("aria-description", "根据当前标题和主题生成")
            assert client.get(covers).json()["selected_cover"]["output_sha256"] == adopted["output_sha256"]
            # A version conflict is not a transient outage. Even a second click
            # must keep the unsaved text and must not bill for a stale request.
            actions.clear()
            save_failure = 409
            local_text = "另外一个窗口改过正文，这句话只在本地。"
            editor.fill(local_text)
            generate.click()
            expect(page.get_by_role("textbox", name="本地未保存正文")).to_have_value(local_text)
            assert actions == ["save"], actions
            actions.clear()
            save_failure = None
            generate.click()
            expect(page.get_by_text("正文未保存，未生成封面。请先查看新版", exact=False)).to_be_visible()
            assert not actions, actions
            browser.close()
            print("Passed: one source notice clears on restore, saved covers survive edits and remain selectable, "
                  "late responses and theme-only undo preserve state, and generation waits for a successful save.")


if __name__ == "__main__":
    main()
