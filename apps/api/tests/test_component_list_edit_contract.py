"""Host-chosen list roles always include every current item after editing."""
from copy import deepcopy
from pathlib import Path
import json

from fastapi.testclient import TestClient
import pytest

from host_fixture import bind_brief
from visual_director.brief_compiler import compile_editorial_brief_recommended
from visual_director.brief_errors import BriefDecisionError
from visual_director.main import create_app
from visual_director.parser import parse_markdown
from visual_director.plan_schema import rebind_component_lists, validate_plan_for_article
from visual_director.renderer import render_preview


def article(items):
    return "# 现场编辑\n\n" + "\n".join(f"{i}. {s}" for i, s in enumerate(items, 1))


def brief(kind):
    path = Path(__file__).resolve().parents[3] / "samples/showcase/brief-01-campus-project-portfolio.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw.update(image_intents=[], sections=[dict(source_block_ids=["block-002"], component_intent=kind,
               semantic_role="logic_sequence" if kind == "logic_path" else "comparison",
               visual_priority="high", reasoning="仅使用这份原文完整列表。")])
    return raw


@pytest.mark.parametrize("kind", ["logic_path", "numbered_insight", "section_summary", "action_checklist"])
def test_rebind_add_reorder_and_shrink_list_losslessly(kind):
    initial = parse_markdown(article(["选定章节", "检查内容", "保存稿件"]))
    plan = compile_editorial_brief_recommended(initial, brief(kind), 5)
    edited = parse_markdown(article(["保存稿件", "新增备注", "检查内容", "选定章节"]))
    with pytest.raises(BriefDecisionError, match=r"slots\[0\].content_bindings"):
        validate_plan_for_article(plan, edited)
    frozen = deepcopy(plan)
    del frozen["basic_roles"]
    expected = deepcopy(frozen)
    rebind_component_lists(frozen, edited)
    assert frozen == expected
    validate_plan_for_article(frozen, edited)
    rebind_component_lists(plan, edited)
    refs = plan["slots"][0]["content_bindings"]["items"]
    assert refs == [f"block-002:item:{i}" for i in range(4)]
    preview = render_preview(edited, plan)
    assert [preview.index(s) for s in edited.blocks[-1].content] == sorted(preview.index(s) for s in edited.blocks[-1].content)
    rebind_component_lists(plan, initial)
    assert len(plan["slots"][0]["content_bindings"]["items"]) == 3


@pytest.mark.parametrize("kind,ok", [("logic_path", True), ("before_after_timeline", False), ("comparison_card", False)])
def test_real_content_editor_never_commits_a_missing_list_item(tmp_path,kind,ok):
    original = ["初始动作", "检查内容", "最后保存"] if ok else ["骑车出门", "坐地铁"]
    proposed = original + ["独立核验新增事项"]
    with TestClient(create_app(str(tmp_path / "list-edit.db"))) as client:
        task = client.post("/api/v1/article-tasks", files={"markdown_file":
            ("list.md", article(original).encode(), "text/markdown")}).json()["task"]
        api = "/api/v1/article-tasks/" + task["id"]
        response = client.post(api + "/generate-plans", json={"mode":"start", "expected_task_version":task["version"],
                               "editorial_brief": bind_brief(client, api, brief(kind)), "planner":"host_agent"})
        assert response.status_code == 202, response.text
        if ok:
            plan, = client.get(api + "/plans").json()["plans"]
            plan_api = api + "/plans/" + plan["id"]
            other_theme = "warm_humanist" if plan["visual_system"] != "warm_humanist" else "pop_poster"
            switched = client.patch(plan_api + "/theme", json={"visual_system": other_theme,
                                    "expected_plan_revision": plan["revision"]})
            assert switched.status_code == 200, switched.text
        editor = client.get(api + "/content-editor").json()
        saved = client.patch(api + "/content-editor", json={"expected_revision": editor["revision"], "target": "block",
                            "block_id":"block-002", "content":proposed})
        if not ok:
            assert saved.status_code == 422
            assert "slots[0].content_bindings" in saved.text
            assert client.get(api + "/content-editor").json() == editor
            return
        assert saved.status_code == 200, saved.text
        output = client.get(saved.json()["preview_url"]).text
        assert all(output.count(text) == 1 for text in proposed)
        # revision 1 predates the fourth item. Undoing the theme and explicitly
        # restoring that old theme must still use the current manuscript.
        revision = switched.json()["revision"]
        for action in ("/undo", "/revisions/1/restore"):
            restored = client.post(plan_api + action, json={"expected_plan_revision": revision})
            assert restored.status_code == 200, restored.text
            revision = restored.json()["revision"]
            output = client.get(restored.json()["preview_url"]).text
            assert all(output.count(text) == 1 for text in proposed)
