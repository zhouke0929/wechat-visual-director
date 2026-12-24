"""New imports preserve the author's public text; existing plans keep their block IDs."""

import json
from io import BytesIO

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from PIL import Image

from host_fixture import bind_brief
from test_agent_image_authority import authored_brief
from visual_director.main import create_app
from visual_director.parser import parse_markdown
from visual_director.preflight import run_preflight


NOTES = """<!-- 编辑批注
# 假标题
私下提醒，勿刊。
![假图](hidden.png)
-->
# 真标题

<!-- 注意 -->公开正文。<!-- 注一 -->同行保留。<!-- 注二 -->

来信<!-- 多行
也不能漏掉 -->结尾。
"""


def test_comments_removed_before_title_and_images():
    result = run_preflight(NOTES)
    assert result.report.planning_allowed
    assert result.parsed.title == "真标题"
    assert result.parsed.image_reference_count == 0
    assert result.original_markdown == NOTES
    assert "私下" not in result.normalized_markdown
    assert "假标题" not in str(result.report.to_dict())
    assert result.parsed.blocks == parse_markdown(NOTES).blocks
    assert [b.content for b in result.parsed.blocks] == ["真标题", "公开正文。同行保留。", "来信\n结尾。"]


@pytest.mark.parametrize("fence", ["```", "~~~~"])
def test_code_is_literal_not_an_image_title_or_comment(fence):
    code = f"{fence}md\n# 代码里的标题\n<!-- 字面量 -->\n![示例](code.png)\n{fence}"
    result = run_preflight(f"{code}\n\n# 正式标题\n\n`<!-- 讲解 -->`<!-- 注释 -->正文\n")
    assert result.report.planning_allowed
    assert result.parsed.title == "正式标题"
    assert result.report.source_decisions == {}
    assert [(b.type, b.content) for b in result.parsed.blocks] == [
        ("paragraph", code), ("heading", "正式标题"), ("paragraph", "`<!-- 讲解 -->`正文")
    ]


def test_unclosed_comment_points_to_original_line_without_echo():
    result = run_preflight("---\ntitle: 标题\n---\n正文\n<!-- 此条私注丢失闭合\n# 假标题")
    assert result.report.status == "BLOCK"
    assert "第 5 行" in str(result.report.to_dict())
    assert "此条私注" not in str(result.report.to_dict())


@pytest.mark.parametrize("labels", [("2025.", "2026."), ("3.", "4."), ("1、", "3、"), ("01.", "02.")])
def test_noncanonical_numbers_stay_in_the_text(labels):
    facts = f"{labels[0]} 开张\n{labels[1]} 搬迁"
    result = run_preflight("# 日期\n\n" + facts)
    assert result.report.planning_allowed
    assert [(b.type, b.content) for b in result.parsed.blocks[1:]] == [("paragraph", facts)]


def test_blank_lines_do_not_renumber_steps_or_cross_text():
    article = parse_markdown("# 步骤\n\n1. 打开\n\n2. 核对\n\n中间说明\n\n1. 保存\n2. 关闭")
    assert [(b.type, b.content) for b in article.blocks[1:]] == [
        ("ordered_list", ["打开", "核对"]), ("paragraph", "中间说明"), ("ordered_list", ["保存", "关闭"])
    ]


def test_blank_line_and_explicit_restart_do_not_flatten_two_lists():
    article = parse_markdown("# 步骤\n\n1. 开始\n2. 中间\n\n1. 重新开始\n2. 结尾")
    assert [b.content for b in article.blocks[1:]] == [["开始", "中间"], ["重新开始", "结尾"]]


def test_pipe_in_code_or_escaped_is_not_a_column():
    article = parse_markdown("# 表格\n\n| 项目 | 结果 |\n|:---|---:|\n|甲\\|乙|`x|y`|\n||尾列|")
    assert article.blocks[-1].content == [["项目", "结果"], ["甲|乙", "`x|y`"], ["", "尾列"]]


@pytest.mark.parametrize("row", ["|甲|乙|丙|", "|甲|", "|甲|乙", "甲|乙|", "甲 | 乙"])
def test_bad_table_points_to_row(row):
    result = run_preflight(f"---\ntitle: 标题\n---\n\n|项目|结果|\n|---|---|\n{row}")
    assert not result.report.planning_allowed
    assert "第 7 行" in str(result.report.to_dict())


def test_table_error_after_promoting_images_points_to_uploaded_line():
    source = "---\ntitle: 标题\n---\n\n前文 ![现场](1.png) 及 ![示例](2.png)\n\n|甲|乙|\n|---|---|\n|一|"
    result = run_preflight(source)
    assert result.report.status == "BLOCK"
    assert "第 9 行" in str(result.report.to_dict())


def test_old_step_with_parenthesized_image_does_not_change_its_ids():
    md = "# 图片示例\n\n1. **看图**  \n   ![图](a(1).png)\n\n后文"
    assert parse_markdown(md, source_parser_version=2).blocks[-1].id == "block-003"
    assert parse_markdown(md).blocks[-1].id == "block-004"


@pytest.mark.parametrize("note,unsafe", [
    ("<!-- 核对过 -->", False),
    ("<!-- 备注\n不要公开\n-->", True),
    ("<!-- 备注 -->公开文字", True),
])
def test_legacy_note_checks_preserve_block_ids_but_stop_unsafe_delivery(tmp_path, note, unsafe):
    with TestClient(create_app(str(tmp_path / "legacy.db"))) as client:
        md = f"# 记录\n\n{note}\n\n正文。"
        task = client.post("/api/v1/article-tasks", files={
            "markdown_file": ("legacy.md", md.encode(), "text/markdown")
        }).json()["task"]
        tid = task["id"]
        url = f"/api/v1/article-tasks/{tid}"
        repo = client.app.state.repository
        summary = repo.get_task(tid)["input_summary"]
        summary["source_parser_version"] = 2
        with repo.connection:
            repo.connection.execute("UPDATE tasks SET input_summary_json=?, normalized_markdown=? WHERE id=?",
                                    (json.dumps(summary), md, tid))
        brief = authored_brief([])
        brief["article"]["article_type"] = task["article_type"]
        start = client.post(url + "/generate-plans", json={
            "mode": "start", "planner": "host_agent", "editorial_brief": bind_brief(client, url, brief),
            "expected_task_version": task["version"],
        })
        assert start.status_code == 202, start.text
        plan, = client.get(url + "/plans").json()["plans"]
        clip = client.get(url + "/clipboard", headers={"X-Local-Intent": "local-operator"},
                          params={"plan_id": plan["id"], "plan_revision": plan["revision"], "content_revision": 0})
        assert clip.status_code == (409 if unsafe else 200)
        assert "不要公开" not in clip.text
        assert repo.get_task(tid)["normalized_markdown"] == md
        if unsafe:
            assert clip.json()["error"]["code"] == "legacy_private_note"


def test_only_a_title_is_not_an_article():
    for md in ["# 空稿", "# 空稿\n\n<!-- 私注 -->\n\n---", "---\ntitle: 标题\n---\n",
               "# 空稿\n\n>\n>", "# 空稿\n\n|  |   |\n| --- | --- |"]:
        assert run_preflight(md).report.status == "BLOCK"
    for md in ["# 图稿\n\n![原图](a.jpg)", "# 短稿\n\n只有一句话。"]:
        assert run_preflight(md).report.planning_allowed


def test_public_text_survives_agent_edit_preview_clipboard_and_freeze(tmp_path):
    target = "https://guide.example/store-(old)?p=1&x=2"
    directions = rf"见[**线路**]({target})的*附页*和**图\*二\***。"
    source = NOTES + f"\n2025. 新店开张\n2026. 搬迁\n\n{directions}\n\n| 名称 | 件数 |\n|---|---|\n|甲\\|乙|12 件|"
    with TestClient(create_app(str(tmp_path / "source.db"))) as client:
        created = client.post("/api/v1/article-tasks", files={
            "markdown_file": ("notes.md", source.encode(), "text/markdown")
        })
        assert created.status_code == 201, created.text
        task = created.json()["task"]
        url = f'/api/v1/article-tasks/{task["id"]}'
        cover = BytesIO()
        Image.new("RGB", (1080, 864), "#cceedd").save(cover, "PNG")
        uploaded = client.post(
            f"{url}/preflight/findings/missing_cover/replace-asset",
            data={"expected_task_version": task["version"]},
            files={"image_file": ("cover.png", cover.getvalue(), "image/png")},
        )
        assert uploaded.status_code == 200
        context = client.get(f"{url}/editorial-brief/context")
        brief = authored_brief([])
        brief["article"]["article_type"] = task["article_type"]
        brief["source_binding"] = context.json()["context"]["source_binding"]
        started = client.post(f"{url}/generate-plans", json={
            "mode": "start", "planner": "host_agent", "editorial_brief": brief,
            "expected_task_version": uploaded.json()["task"]["version"],
        })
        assert started.status_code == 202, started.text
        editor = client.get(f"{url}/content-editor").json()
        assert editor["blocks"][1]["content"] == "公开正文。同行保留。"
        assert editor["blocks"][-2]["content"] == directions
        assert editor["blocks"][-1]["content"][1] == ["甲|乙", "12 件"]
        edited = client.patch(f"{url}/content-editor", json={
            "expected_revision": editor["revision"], "target": "block",
            "block_id": "block-002", "content": "公开正文。同行已改。",
        })
        assert edited.status_code == 200, edited.text
        plan, = client.get(f"{url}/plans").json()["plans"]
        preview = client.get(edited.json()["preview_url"])
        clip = client.get(f"{url}/clipboard", headers={"X-Local-Intent": "local-operator"}, params={
            "plan_id": plan["id"], "plan_revision": plan["revision"], "content_revision": edited.json()["revision"]
        })
        frozen = client.post(f"{url}/publication-revisions", headers={"Idempotency-Key": "source-freeze"},
                             json={"expected_task_version": client.get(url).json()["task"]["version"]})
        assert frozen.status_code == 201, frozen.text
        saved = client.get(f'/api/v1/publication-revisions/{frozen.json()["revision"]["id"]}/content')
        for response in (context, edited, preview, clip, saved):
            assert response.status_code == 200
            assert not any(private in response.text for private in ("私下提醒", "假标题", "hidden.png", "注一"))
        assert 'data-inline-literal="*"' in preview.text
        assert "data-inline-literal" not in clip.json()["html"] and "data-inline-literal" not in saved.text
        for html in (preview.text, clip.json()["html"], saved.text):
            doc = BeautifulSoup(html, "html.parser")
            public = doc.get_text()
            positions = [public.index(text) for text in ("公开正文。同行已改。", "2025. 新店开张", "2026. 搬迁", "甲|乙", "12 件")]
            assert positions == sorted(positions)
            assert [len(row.select("th,td")) for row in doc.select("table tr")] == [2, 2]
            link, = doc.select("a")
            assert link["href"] == target and link.strong.get_text() == "线路"
            assert doc.em.get_text() == "附页" and "见线路的附页和图*二*。" in public
            assert any(node.get_text() == "图*二*" for node in doc.select("strong"))
