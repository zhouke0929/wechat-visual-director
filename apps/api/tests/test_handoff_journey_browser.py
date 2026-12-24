"""S3 exit: one manuscript through the host CLI, the author's browser and the final local bundle."""
import hashlib
import json
from io import BytesIO
from zipfile import ZipFile

import pytest
from bs4 import BeautifulSoup
from PIL import Image

# Other test helpers import main, which initializes a database. Load them only
# inside the journey after isolated_app has redirected configuration and storage.
from test_backup_catalog import isolated_app  # noqa: F401 - fixture used by settings_page
from test_settings_backups_browser import settings_page  # noqa: F401 - isolated loopback app and real browser
from visual_director import cli


TITLE = "窗边的木椅"
SCENE = "午后的光落在窗边那把刚修好的木椅上。"
ORIGINAL = "院子里还有一把。"
LOCAL = "我决定把另一把椅子也搬到窗前。"
REMOTE = "邻居也来帮忙了。"


@pytest.fixture
def host(settings_page, capsys, monkeypatch):
    page, _, _ = settings_page
    base = page.url.removesuffix("/settings")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")

    def invoke(*args):
        code = cli.run([*args, "--api-base", base + "/api/v1", "--web-base", base, "--json"])
        output = capsys.readouterr().out
        assert code == 0, output
        return json.loads(output)

    return invoke


def deliver(host, tmp_path):
    from test_agent_image_authority import authored_brief

    source = tmp_path / "chair.md"
    source.write_text(f"# {TITLE}\n\n{SCENE}\n\n{ORIGINAL}", encoding="utf-8")
    created = host("task", "create", "--file", str(source), "--no-start")
    assert not created["review_url"] and host("task", "list")["total"] == 0
    task_id = created["task_id"]
    read = host("task", "context", task_id)
    context = read["context"]
    brief = authored_brief([{
        "anchor_block_id": "block-002", "source_block_ids": ["block-002"], "purpose": "atmosphere",
        "necessity": "recommended", "aspect_ratio": "16:9", "visual_metaphor": SCENE,
        "forbidden_elements": ["text_in_model_image", "logo", "qr_code"],
    }])
    brief["article"]["article_type"] = context["planner_input"]["requested_article_type"]
    brief["source_binding"] = context["source_binding"]
    brief["cover_concept"] = {
        "source_refs": [{"block_id": "block-002", "quote": SCENE}],
        "scene": "一束阳光照亮木椅新修补的椅背，窗框在木地板上投下影子。",
    }
    plan = tmp_path / "brief.json"
    plan.write_text(json.dumps(brief, ensure_ascii=False), encoding="utf-8")
    ready = host("task", "plan", task_id, "--brief", str(plan),
                 "--expected-task-version", str(read["expected_task_version"]), "--no-start")
    assert ready["review_url"] and host("task", "list")["total"] == 1
    return task_id, ready["review_url"]


def send_image(host, task_id, role, path, color):
    from test_api_workflow import _png_bytes

    context = host("image", "context", task_id, "--asset-type", role, "--no-start")
    request, = context["requests"]
    path.write_bytes(_png_bytes(1080, 864, color) if role == "cover" else _png_bytes(960, 540, color))
    if role == "cover":
        args = ["--expected-cover-candidate-count", str(request["expected_cover_candidate_count"])]
    else:
        args = ["--slot-id", request["image_slot_id"], "--expected-image-revision", str(request["expected_image_revision"])]
    receipt = host("image", "import", task_id, "--asset-type", role, "--plan-id", context["plan_id"],
                   "--request-id", request["request_id"], "--expected-plan-revision",
                   str(request["expected_plan_revision"]), *args, "--file", str(path), "--no-start")
    assert receipt["next_action"] == "human_review"
    return receipt


def field(page):
    return page.frame_locator("iframe.preview-frame").locator('[data-workbench-inline-block-id="block-003"]')


def accept_images(page, pw, plan):
    from test_cover_workspace_browser import expect_current
    from test_editor_return_browser import NOTICE, return_to

    return_to(page)
    notice = page.locator(NOTICE)
    pw.expect(notice).to_contain_text("查看封面")
    pw.expect(notice).to_contain_text("查看配图")
    placeholder = page.frame_locator("iframe.preview-frame").locator(".image-slot-anchor")
    pw.expect(placeholder).to_contain_text("建议配图：" + SCENE)
    notice.get_by_text("查看配图").click()
    slots = plan + "/image-slots"
    slot, = page.request.get(slots).json()["items"]
    assert not slot["state"]["selected_candidate_id"]
    body, = slot["state"]["candidates"]
    page.get_by_role("button", name="放大并审核", exact=True).click()
    with page.expect_response("**/candidates/" + body["id"] + "/accept") as response:
        page.get_by_role("button", name="采用此图", exact=True).click()
    assert response.value.ok, response.value.text()
    pw.expect(page.get_by_role("button", name="查看已采用图片")).to_be_visible()
    updated, = page.request.get(slots).json()["items"]
    assert updated["state"]["selected_candidate_id"] == body["id"]
    # Reviewing a body image must not lose the other half of the handoff.
    cover_tab = page.get_by_role("tab", name="文章封面")
    pw.expect(cover_tab).to_contain_text("待选择")
    pw.expect(notice.get_by_text("查看配图")).to_have_count(0)
    notice.get_by_role("button", name="查看封面").press("Enter")
    pw.expect(cover_tab).to_have_attribute("aria-selected", "true")
    pw.expect(notice).to_have_count(0)
    covers = plan + "/cover-candidates"
    pending = page.request.get(covers).json()
    assert not pending["selected_cover"]
    first, second = sorted(pending["candidates"], key=lambda c: c["candidate_index"])
    card = page.locator("#cover-candidate-" + second["id"])
    with page.expect_response(covers + "/" + second["id"] + "/select") as selected:
        card.get_by_role("button", name="采用", exact=True).click()
    assert selected.value.ok, selected.value.text()
    pw.expect(card.get_by_role("button", name="已采用")).to_be_disabled()
    pw.expect(page.locator("#cover-candidate-" + first["id"]).get_by_role("button", name="采用")).to_be_enabled()
    workspace = page.request.get(covers).json()
    assert [c["id"] for c in workspace["candidates"] if c["selected"]] == [second["id"]]
    cover = workspace["selected_cover"]
    expect_current(page, pw, cover)
    rendered = page.request.get(cover["content_url"]).body()
    assert hashlib.sha256(rendered).hexdigest() == cover["output_sha256"]
    with Image.open(BytesIO(rendered)) as im:
        assert im.size == (900, 383)
        actual = im.convert("RGB").getpixel((450, 191))
        assert max(abs(a - b) for a, b in zip(actual, (50, 20, 180))) < 6
    return slot["image_slot_id"], body, cover, second["id"]


def test_return_in_two_batches_keeps_body_link_after_cover_selection(settings_page, host, tmp_path):
    from test_editor_return_browser import NOTICE, return_to

    page, pw, _ = settings_page
    page.set_viewport_size({"width": 375, "height": 900})
    task_id, link = deliver(host, tmp_path)
    page.goto(link, wait_until="networkidle")
    notice = page.locator(NOTICE)
    send_image(host, task_id, "body_image", tmp_path / "scene.png", (20, 82, 65))
    return_to(page)
    pw.expect(notice).to_contain_text("查看配图")
    send_image(host, task_id, "cover", tmp_path / "cover.png", (50, 20, 180))
    return_to(page)
    notice.get_by_role("button", name="查看封面").click()
    page.get_by_role("button", name="采用", exact=True).click()
    pw.expect(page.get_by_role("button", name="已采用", exact=True)).to_be_disabled()
    pw.expect(notice.get_by_text("查看封面")).to_have_count(0)
    notice.get_by_role("button", name="查看配图").click()
    pw.expect(page.locator(".candidate-preview-button")).to_be_focused()
    pw.expect(page.get_by_role("button", name="放大并审核")).to_be_visible()
    pw.expect(notice).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def change_then_restore(page, pw):
    theme = page.locator("[data-current-theme]")
    initial = theme.get_attribute("data-current-theme")
    target = "structured_grid" if initial != "structured_grid" else "pop_poster"
    page.locator(f'button[data-theme="{target}"]').click()
    pw.expect(theme).to_have_attribute("data-current-theme", target)
    page.get_by_role("button", name="回到上一版", exact=True).click()
    pw.expect(theme).to_have_attribute("data-current-theme", initial)
    pw.expect(field(page)).to_have_text(ORIGINAL)
    return initial


def edit_text(page, pw, task, conflict):
    from test_editor_return_browser import other_editor
    from test_inline_integrity_browser import blur, saved

    if conflict:
        peer = other_editor(page)
        try:
            peer.get_by_role("tab", name="内容校对", exact=True).click()
            field(peer).fill(REMOTE)
            blur(peer)
            pw.expect(field(peer)).to_have_text(REMOTE)
            pw.expect(field(page)).to_have_text(ORIGINAL)
            with page.expect_response(lambda r: saved(r) and r.status == 409):
                field(page).fill(LOCAL)
                page.locator(".preview-simulation-note").click()
            pw.expect(page.locator(".preview-editing-note")).to_have_attribute("data-state", "error")
            pw.expect(field(page)).to_have_text(LOCAL)
            assert page.request.get(task + "/publication-revisions").json()["items"] == []
            with page.expect_navigation(url=page.url):
                page.get_by_role("button", name="查看新版").click()
            pw.expect(field(page)).to_have_text(REMOTE)
            pw.expect(page.get_by_role("textbox", name="本地未保存正文")).to_have_value(LOCAL)
        finally:
            peer.close()
    final = REMOTE + LOCAL if conflict else LOCAL
    field(page).fill(final)
    blur(page)
    pw.expect(field(page)).to_have_text(final)
    if conflict:
        page.get_by_role("button", name="丢弃本地副本").click()
    return final


@pytest.mark.parametrize("conflict", [False, True], ids=["clean", "conflict"])
def test_author_and_host_through_local_delivery(settings_page, host, tmp_path, conflict):
    from test_delivery_guard_browser import _freeze
    from test_history_return_browser import return_to_window

    page, pw, _ = settings_page
    page.goto("/", wait_until="networkidle")
    pw.expect(page.locator(".first-story")).to_be_visible()
    navigations, writes, errors = [], [], []
    page.on("framenavigated", lambda f: navigations.append(f.url) if f == page.main_frame else None)
    page.on("request", lambda r: writes.append(r.url) if r.method in ("PATCH", "POST", "DELETE") else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    task_id, link = deliver(host, tmp_path)
    return_to_window(page)
    pw.expect(page.locator(".recent-story").get_by_role("heading", name=TITLE)).to_be_visible()
    page.get_by_role("link", name="继续编辑").click()
    pw.expect(page).to_have_url(link)
    page.get_by_role("tab", name="内容校对", exact=True).click()
    pw.expect(field(page)).to_have_text(ORIGINAL)
    page.wait_for_load_state("networkidle")
    task = link.split("/tasks/")[0] + "/api/v1/article-tasks/" + task_id
    theme = change_then_restore(page, pw)
    final = edit_text(page, pw, task, conflict)
    page.get_by_role("tab", name="配图审核").click()
    image = send_image(host, task_id, "body_image", tmp_path / "scene.png", (20, 82, 65))
    send_image(host, task_id, "cover", tmp_path / "red.png", (199, 20, 50))
    send_image(host, task_id, "cover", tmp_path / "blue.png", (50, 20, 180))
    plan = task + "/plans/" + image["plan_id"]
    slot, body, cover, second = accept_images(page, pw, plan)
    pw.expect(page.locator("[data-current-theme]")).to_have_attribute("data-current-theme", theme)
    frozen = _freeze(page, task)
    assert frozen.status == 201, frozen.text()
    pw.expect(page.get_by_role("link", name="下载交付包")).to_be_visible()
    assert not errors
    # Only the explicit "查看新版" conflict resolution may reload the document.
    assert navigations == ([link, link] if conflict else [link])
    assert writes == [
        plan + "/theme", plan + "/theme/undo",
        *([task + "/content-editor"] * (2 if conflict else 1)),
        f"{plan}/image-slots/{slot}/candidates/{body['id']}/accept",
        f"{plan}/cover-candidates/{second}/select", task + "/publication-revisions",
    ]
    verify_bundle(page, task, frozen.json()["revision"], final, slot, body, cover)
    # Replaying the host import and checking the task must agree about this frozen edition.
    status = host("task", "status", task_id)
    replay = host("task", "create", "--file", str(tmp_path / "chair.md"), "--no-start")
    assert replay["idempotency_replayed"] and replay["task_id"] == task_id
    assert replay["next_action"] == status["next_action"] == "ready_to_confirm"
    assert status["next_action"] == page.request.get(task).json()["next_action"]
    assert replay["review_url"] == status["review_url"] == link
    assert page.request.get(task + "/draft-operations").json()["items"] == []


def verify_bundle(page, task, revision, final, slot, body, cover):
    current = page.request.get(task).json()["task"]
    assert current["status"] == "publication_frozen"
    assert current["active_publication_revision_id"] == revision["id"]
    assert page.request.get(task + "/draft-operations").json()["items"] == []
    with page.expect_download() as download:
        page.get_by_role("link", name="下载交付包").click()
    assert download.value.url.endswith(f"/api/v1/publication-revisions/{revision['id']}/bundle")
    with ZipFile(download.value.path()) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["revision_id"] == revision["id"]
        assert manifest["title"] == TITLE
        assert manifest["frozen_html_hash"] == revision["frozen_html_hash"]
        assert manifest["asset_manifest_hash"] == revision["asset_manifest_hash"]
        assets = manifest["assets"]
        assert {p for p in archive.namelist() if p.startswith("assets/")} == {
            "assets/" + a["relative_filename"] for a in assets
        }
        for asset in assets:
            raw = archive.read("assets/" + asset["relative_filename"])
            assert hashlib.sha256(raw).hexdigest() == asset["output_sha256"]
        illustration, = [a for a in assets if a["asset_role"] == "planned_image"]
        front, = [a for a in assets if a["asset_role"] == "cover"]
        assert illustration["asset_token"] == "planned-" + slot
        assert illustration["output_sha256"] == body["output_sha256"]
        assert front["output_sha256"] == cover["output_sha256"]
        markdown = archive.read("article.md").decode()
        assert "cover: ./assets/" + front["relative_filename"] in markdown
        html = BeautifulSoup(archive.read("article.html").decode(), "html.parser")
        text = html.get_text(strip=True)
        assert SCENE in text and final in text and ORIGINAL not in text
        assert "recommended" not in text
        anchor, = html.select(".image-slot-anchor")
        assert anchor["id"] == slot
        src = "./assets/" + illustration["relative_filename"]
        assert [img["src"] for img in anchor.select("img[src]")].count(src) == 1
