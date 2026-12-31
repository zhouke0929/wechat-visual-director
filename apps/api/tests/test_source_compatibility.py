"""Reopen real API snapshots in an isolated database, never migrate on read."""

import json
from io import BytesIO

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from PIL import Image

from host_fixture import bind_brief
from visual_director.brief_compiler import apply_visual_system, compile_editorial_brief
from visual_director.main import create_app
from visual_director.parser import SOURCE_PARSER_VERSION, parse_markdown
from visual_director.renderer import render_preview


@pytest.mark.parametrize("version", [None, 2, 3, SOURCE_PARSER_VERSION],
                         ids=["v1_1_snapshot", "v1_2_snapshot", "parser_v3", "explicit_empty_roles"])
def test_reopen_switch_edit_freeze_and_continue_keep_task_semantics(tmp_path, version):
    legacy = version is None
    markdown = (
        "# 信号记录\n\n写这篇的时候，我还顺手试了一遍回复的两种状态，想看看读数究竟会不会随之改变。"
        "\n\n✅ 已确认\n❌ 已确认\n\n## 请选择入口\n\n- [报名](https://example.org/enroll)\n- [取消](https://example.org/cancel)"
        "\n\n1. 检查\n\n2. 发布\n\n这一段是之后由编辑修改的记录。"
    )
    brief = {"schema_version": "editorial_brief.v0.1", "facts_locked": True,
             "article": {"article_type": "viewpoint_trend", "audience": ["编辑"], "reader_task": "理解试验", "narrative": "原样阅读记录"},
             "art_direction": {"tone": ["清晰"], "palette_roles": ["deep_navy", "warm_ivory"],
                               "style_family": "editorial_paper_cut", "avoid_recent_patterns": []},
             "sections": [], "image_intents": []}
    app = create_app(str(tmp_path / "compat.db"))
    repo = app.state.repository
    with TestClient(app) as client:
        created = client.post("/api/v1/article-tasks", files={"markdown_file": ("note.md", markdown.encode(), "text/markdown")})
        assert created.status_code == 201
        task = created.json()["task"]
        tid = task["id"]
        url = f"/api/v1/article-tasks/{tid}"
        image = BytesIO()
        Image.new("RGB", (1080, 864), "#cceedd").save(image, "PNG")
        cover = client.post(f"{url}/preflight/findings/missing_cover/replace-asset", data={"expected_task_version": task["version"]},
                            files={"image_file": ("cover.png", image.getvalue(), "image/png")})
        assert cover.status_code == 200
        task_version = cover.json()["task"]["version"]
        if version != SOURCE_PARSER_VERSION:
            summary = repo.get_task(tid)["input_summary"]
            if legacy:
                del summary["source_parser_version"]
            else:
                summary["source_parser_version"] = version
            with repo.connection:
                repo.connection.execute("UPDATE tasks SET input_summary_json=? WHERE id=?", (json.dumps(summary), tid))
        if legacy:
            article = parse_markdown(markdown, legacy_semantics=True)
            plan = compile_editorial_brief(article, brief, 5)
            plan.pop("basic_roles")
            plan = apply_visual_system(plan, "light_reading")
            repo.save_first_plan(tid, task_version, plan, render_preview(article, plan, brand_profile=app.state.brand_profile))
        else:
            response = client.post(f"{url}/generate-plans", json={"planner": "host_agent", "mode": "start", "expected_task_version": task_version,
                                                                   "editorial_brief": bind_brief(client, url, brief)})
            assert response.status_code == 202, response.text
        pid = client.get(url).json()["task"]["selected_plan_id"]
        plan_url = f"{url}/plans/{pid}"
        def assert_state():
            snapshot = client.get(plan_url).json()["plan"]
            editor = client.get(f"{url}/content-editor").json()
            context = client.get(f"{url}/editorial-brief/context").json()["context"]["planner_input"]["article"]["blocks"]
            doc = BeautifulSoup(client.get(editor["preview_url"]).text, "html.parser")
            assert ("basic_roles" not in snapshot) if legacy else snapshot["basic_roles"] == {}
            assert repo.get_task(tid)["input_summary"].get("source_parser_version") == version
            assert editor["blocks"][-1]["block_id"] == ("block-007" if (version or 1) >= 3 else "block-008")
            assert [(b["block_id"], b["content"]) for b in context] == [(b["block_id"], b["content"]) for b in editor["blocks"]]
            assert context[2]["content"] == (["已确认", "已确认"] if legacy else ["✅ 已确认", "❌ 已确认"])
            assert context[4]["type"] == ("reference_list" if legacy else "unordered_list")
            assert doc.select_one('[data-editor-block-ids="block-002"]').name == ("section" if legacy else "p")
            menu = doc.select_one('[data-editor-block-ids="block-005"]')
            assert [(a.get_text(), a["href"]) for a in menu.select("a")] == [
                ("报名", "https://example.org/enroll"), ("取消", "https://example.org/cancel"),
            ]
            assert len(menu.select('[data-content-role="reference-item"]')) == (2 if legacy else 0)
            return editor, snapshot
        editor, snapshot = assert_state()
        theme = "toy_storybook" if snapshot["visual_system"] != "toy_storybook" else "light_reading"
        switched = client.patch(f"{plan_url}/theme", json={"visual_system": theme, "expected_plan_revision": snapshot["revision"]})
        assert switched.status_code == 200, switched.text
        editor, _ = assert_state()
        def edit(text):
            revision = client.get(f"{url}/content-editor").json()["revision"]
            result = client.patch(f"{url}/content-editor", json={"expected_revision": revision, "target": "block", "block_id": editor["blocks"][-1]["block_id"], "content": text})
            assert result.status_code == 200, result.text
            assert result.json()["blocks"][-1]["content"] == text
        edit("这是第一次校对后的记录。")
        assert_state()
        frozen = client.post(f"{url}/publication-revisions", headers={"Idempotency-Key": "freeze-compat"},
                             json={"expected_task_version": client.get(url).json()["task"]["version"]})
        assert frozen.status_code == 201, frozen.text
        frozen = frozen.json()
        rev_url = '/api/v1/publication-revisions/' + frozen["revision"]["id"]
        original = client.get(rev_url + "/content").content
        continued = client.post(rev_url + "/continue-editing", json={"expected_task_version": frozen["task"]["version"]})
        assert continued.status_code == 200, continued.text
        assert continued.json()["task"]["id"] == tid  # Reopens, does not fork or recreate the plan.
        edit("这是解冻后再次校对的记录。")
        editor, _ = assert_state()
        assert editor["plan_id"] == pid
        assert "这是解冻后再次校对的记录。" in client.get(editor["preview_url"]).text
        assert client.get(rev_url + "/content").content == original
