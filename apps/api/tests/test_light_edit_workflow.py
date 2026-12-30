"""One task, one editable proof: exercise the host, workbench and delivery contract."""
import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from test_api_workflow import _png_bytes
from test_backup_catalog import isolated_app  # noqa: F401
from test_delivery_guard import _copy, _freeze, _preview
from visual_director.image_provider import ManualImageProvider


FIRST = "我把手里的两周退餐单拿在手里，从头到尾又重新数了一遍。"
FIRST_NEW = "我拿着两周的退餐单，从头到尾又数了一遍。"
SECOND = "至于这 5 个人里面，到底有几个人是因为能晚一点走才来的，这个事儿我是真不知道。"
SECOND_NEW = "这 5 个人里，到底有几个是因为能晚一点走才来的？我是真不知道。"
THIRD = "最后这张表，我还得再从头到尾重新核对一遍。"
THIRD_NEW = "最后这张表，我还得从头到尾再核对一遍。"
ARTICLE = f"""# 傍晚的食堂

今天食堂收得早。{FIRST}

## 没领饭的人

{SECOND}

师傅说：“也许是因为下雨。”

{THIRD}
"""


@pytest.fixture
def desk(isolated_app, tmp_path):
    app = isolated_app(str(tmp_path / "edits.db"), image_provider=ManualImageProvider())
    with closing(app.state.repository.connection), TestClient(app) as client:
        yield client


def _create(client, enabled=True, source=ARTICLE, key=None):
    return client.post("/api/v1/article-tasks",
                       headers={"Idempotency-Key": key} if key else {},
                       files={"markdown_file": ("note.md", source.encode(), "text/markdown")},
                       data={"allow_light_edits": "true"} if enabled else {})


def _planning(client, url, edits=((FIRST, FIRST_NEW), (SECOND, SECOND_NEW), (THIRD, THIRD_NEW))):
    info = client.get(url + "/editorial-brief/context").raise_for_status().json()
    ctx = info["context"]
    article = ctx["planner_input"]["article"]
    def suggestion(old, new):
        bid = next(b["block_id"] for b in article["blocks"] if old in b["content"])
        return {"original": old, "replacement": new, "block_id": bid}
    brief = {
        "schema_version": "editorial_brief.v0.1", "source_binding": ctx["source_binding"],
        "article": {"article_type": ctx["planner_input"]["requested_article_type"], "audience": ["师生"],
                    "reader_task": "核对退餐记录", "narrative": "数清退餐单，再看哪些结论还不能下。"},
        "art_direction": {"tone": ["清晰"], "palette_roles": ["deep_navy", "warm_ivory"],
                          "style_family": "editorial_paper_cut", "avoid_recent_patterns": []},
        "sections": [], "image_intents": [], "facts_locked": True,
        "light_edits": [suggestion(old, new) for old, new in edits],
    }
    return {"mode": "start", "expected_task_version": info["expected_task_version"], "editorial_brief": brief}


def _url(created):
    return "/api/v1/article-tasks/" + created.raise_for_status().json()["task"]["id"]


def _plan(client, url, payload=None):
    return client.post(url + "/generate-plans", json=payload or _planning(client, url))


def _editor(client, url):
    return client.get(url + "/content-editor").raise_for_status().json()


def _body(doc):
    return {"expected_revision": doc["revision"], "expected_delivery_guard": doc["delivery_guard"]}


def _restore(client, url, doc, *ids, **overrides):
    return client.post(url + "/content-editor/restore",
                       json={**_body(doc), "confirm": True, "ids": list(ids), **overrides})


def _manual(client, url, doc, index, new):
    return client.patch(url + "/content-editor", json={
        **_body(doc), "target": "block", "block_id": doc["light_edits"][index]["block_id"], "content": new,
    }).raise_for_status().json()


def test_opt_out_cannot_be_overridden_by_the_brief_or_an_import_retry(desk):
    url = _url(_create(desk, False, key="same"))
    assert _create(desk, key="same").status_code == 409
    ctx = desk.get(url + "/editorial-brief/context").json()["context"]
    assert "light_edits" not in ctx["json_schema"]["properties"]
    assert _plan(desk, url).status_code == 202
    doc = _editor(desk, url)
    assert "light_edits" not in doc
    assert FIRST in desk.get(doc["preview_url"]).text
    assert _restore(desk, url, doc, "light-1").status_code == 422


def test_first_plan_is_atomic_bound_and_skips_only_invalid_edits(desk):
    url = _url(_create(desk, key="a"))
    payload = _planning(desk, url)
    brief = payload["editorial_brief"]
    a, b, c = brief["light_edits"]
    brief["cover_concept"] = {"scene": "窗边摆着一叠纸", "source_refs": [
        {"block_id": a["block_id"], "quote": FIRST_NEW},
    ]}
    assert _plan(desk, url, payload).status_code == 422
    assert _planning(desk, url)["editorial_brief"]["source_binding"] == brief["source_binding"]
    assert desk.get(url + "/content-editor").status_code == 409
    brief["cover_concept"]["source_refs"][0]["quote"] = FIRST
    brief["light_edits"] = [None, a, {**b, "replacement": "这 4 个人。"}, c]
    result = _plan(desk, url, payload).raise_for_status().json()
    assert result["accepted_decisions"]["light_edit_count"] == 1
    doc = _editor(desk, url)
    assert set(doc["light_edits"][0]) == {"id", "original", "replacement", "block_id", "status"}
    html = desk.get(doc["preview_url"]).text
    assert FIRST in html and SECOND in html and THIRD_NEW in html and THIRD not in html
    assert _plan(desk, url, payload).status_code == 409
    assert _url(_create(desk, key="a")) == url
    assert _editor(desk, url) == doc
    assert "light_edits" not in desk.get(url).json()["task"]
    task = desk.app.state.repository.get_task(url.split("/")[-1])
    assert task["markdown"] == ARTICLE and THIRD in task["normalized_markdown"]


def test_unit_changes_never_reach_preview_or_copy_and_valid_edit_is_reversible(desk):
    unsafe = [
        ("步行 3 公里。", "步行 3 英里。"),
        ("气温升高 3 摄氏度。", "气温升高 3 华氏度。"),
        ("气温升高一度。", "气温升高。"),
    ]
    source = ARTICLE + "".join(f"\n{old}\n" for old, _ in unsafe)
    url = _url(_create(desk, source=source))
    payload = _planning(desk, url, [*unsafe, (THIRD, THIRD_NEW)])
    result = _plan(desk, url, payload).raise_for_status().json()
    assert result["accepted_decisions"]["light_edit_count"] == 1

    def check_proof(expected, absent):
        doc = _editor(desk, url)
        preview = desk.get(doc["preview_url"]).raise_for_status().text
        copied = _copy(desk, url, _preview(desk, url)).raise_for_status().json()["html"]
        for html in (preview, copied):
            assert expected in html and absent not in html
            for old, new in unsafe:
                assert old in html and new not in html
        return doc

    doc = check_proof(THIRD_NEW, THIRD)
    _restore(desk, url, doc, doc["light_edits"][0]["id"]).raise_for_status()
    check_proof(THIRD, THIRD_NEW)


def test_restore_protects_manual_edits_and_requires_current_confirmation(desk):
    url = _url(_create(desk))
    assert _plan(desk, url).raise_for_status().json()["accepted_decisions"]["light_edit_count"] == 3
    doc = _editor(desk, url)
    a, b, c = [e["id"] for e in doc["light_edits"]]
    for confirm in (False, 1, "true"):
        assert _restore(desk, url, doc, a, confirm=confirm).status_code == 422
    assert _restore(desk, url, doc, a, "other").status_code == 422
    assert _editor(desk, url) == doc
    saved = _manual(desk, url, doc, 0, "作者后来补的开场。" + FIRST_NEW)
    current = _manual(desk, url, saved, 1, "这里我还得再去问问。")
    assert [e["status"] for e in current["light_edits"]] == ["active", "manual", "active"]
    assert _restore(desk, url, doc, a, c).status_code == 409
    assert _restore(desk, url, current, a, b, c).status_code == 422
    assert _editor(desk, url) == {k: v for k, v in current.items() if k != "saved_at"}
    restored = _restore(desk, url, current, a, c).raise_for_status().json()
    assert restored["revision"] == current["revision"] + 1
    assert _restore(desk, url, current, a, c).status_code == 409
    assert _restore(desk, url, restored, c).status_code == 422
    html = desk.get(_editor(desk, url)["preview_url"]).text
    assert "作者后来补的开场。" + FIRST in html and "这里我还得再去问问。" in html and THIRD in html


def test_edits_follow_the_content_through_theme_copy_and_freeze(desk):
    url = _url(_create(desk))
    version = desk.get(url).json()["task"]["version"]
    desk.post(url + "/preflight/findings/missing_cover/replace-asset",
              data={"expected_task_version": version},
              files={"image_file": ("cover.png", _png_bytes(1080, 864), "image/png")}).raise_for_status()
    _plan(desk, url).raise_for_status()
    doc = _editor(desk, url)
    a, b, _ = [e["id"] for e in doc["light_edits"]]
    plan = desk.get(url + "/plans").json()["plans"][0]
    path = url + "/plans/" + plan["id"]
    theme = "pop_poster" if plan["visual_system"] != "pop_poster" else "structured_grid"
    desk.patch(path + "/theme", json={"visual_system": theme, "expected_plan_revision": plan["revision"]}).raise_for_status()
    assert _restore(desk, url, doc, a).status_code == 409
    switched = _editor(desk, url)
    assert switched["light_edits"] == doc["light_edits"]
    _restore(desk, url, switched, a).raise_for_status()
    current = _editor(desk, url)
    request = _preview(desk, url)
    copied = _copy(desk, url, request).raise_for_status().json()["html"]
    frozen = _freeze(desk, url, request).raise_for_status().json()["revision"]
    for html in (copied, desk.get(frozen["preview_url"]).raise_for_status().text):
        assert FIRST in html and SECOND_NEW in html and FIRST_NEW not in html and SECOND not in html
    assert "light_edits" not in _editor(desk, url)
    assert _restore(desk, url, current, b).status_code == 409


def test_same_paragraph_on_each_side_of_an_imported_picture(desk):
    source = ARTICLE.replace(SECOND, f"{SECOND}\n\n![退餐记录](./note.png)\n\n{SECOND}")
    url = _url(_create(desk, source=source))
    detail = desk.get(url).json()
    findings = detail["input_summary"]["preflight_report"]["findings"]
    image = next(f for f in findings if f["code"] == "source_image_requires_import")
    desk.post(url + "/preflight/findings/source_image_requires_import/replace-asset",
              data={"expected_task_version": detail["task"]["version"], "block_id": image["block_id"]},
              files={"image_file": ("note.png", _png_bytes(), "image/png")}).raise_for_status()
    payload = _planning(desk, url)
    brief = payload["editorial_brief"]
    brief["light_edits"] = [{**brief["light_edits"][1], "block_id": "block-006"}]
    _plan(desk, url, payload).raise_for_status()
    doc = _editor(desk, url)
    copied = _copy(desk, url, _preview(desk, url)).raise_for_status().json()["html"]
    assert copied.index(SECOND) < copied.index("data:image/") < copied.index(SECOND_NEW)
    _restore(desk, url, doc, doc["light_edits"][0]["id"]).raise_for_status()
    restored = _copy(desk, url, _preview(desk, url)).raise_for_status().json()["html"]
    assert restored.count(SECOND) == 2 and SECOND_NEW not in restored
    assert restored.index(SECOND) < restored.index("data:image/") < restored.rindex(SECOND)
    assert copied.split("data:image/", 1)[1].split('"')[0] == restored.split("data:image/", 1)[1].split('"')[0]


def test_failed_first_preview_write_cannot_leave_orphan_edits(desk):
    url = _url(_create(desk))
    payload = _planning(desk, url)
    repo = desk.app.state.repository
    task_id = url.split("/")[-1]
    before = repo.get_task(task_id)
    repo.connection.execute("""
        CREATE TRIGGER preview_failure BEFORE INSERT ON artifacts
        BEGIN SELECT RAISE(ABORT, 'preview write failed'); END
    """)
    with pytest.raises(sqlite3.IntegrityError, match="preview write failed"):
        _plan(desk, url, payload)
    repo.connection.execute("DROP TRIGGER preview_failure")
    current = repo.get_task(task_id)
    for key in ("version", "content_edits", "light_edits", "review_path"):
        assert current[key] == before[key]
    _plan(desk, url, payload).raise_for_status()
    assert len(_editor(desk, url)["light_edits"]) == 3
