"""Exercise the public boundary, including the actual HTML handed to the editor."""
import json
from pathlib import Path

from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
import pytest

from host_fixture import bind_brief
from visual_director.editorial_brief import EditorialBrief
from visual_director.main import create_app

ROOT = Path(__file__).resolve().parents[3]
ARTICLE = """# 日历

先谈出发之前。

这只是一条建议，不是待办事项。

- 星期一
- 星期二

写这篇的时候，我还顺手去查了第二份记录，从头到尾看了一遍日历上的日期。
"""


def new_task(client):
    r = client.post("/api/v1/article-tasks", files={"markdown_file": ("calendar.md", ARTICLE.encode(), "text/markdown")})
    assert r.status_code == 201
    t = r.json()["task"]
    return f'/api/v1/article-tasks/{t["id"]}', t["version"]


def submit(client, url, version, **overrides):
    brief = json.loads((ROOT / "samples/showcase/brief-01-campus-project-portfolio.json").read_text(encoding="utf-8"))
    brief.update({"sections": [], "image_intents": [], **overrides})
    return client.post(url+"/generate-plans", json={"mode": "start", "planner": "host_agent",
                       "expected_task_version": version, "editorial_brief": bind_brief(client, url, brief)})


def test_opening_and_list_decision_survives_theme_and_delivery(tmp_path):
    with TestClient(create_app(str(tmp_path/"article.db"))) as c:
        url, version = new_task(c)
        response = submit(c, url, version, basic_roles=[{"block_id":"block-002","role":"lead"}])
        assert response.status_code == 202, response.text
        assert response.json()["accepted_decisions"] == {"basic_roles":{"block-002":"lead"},"components":[],"images":[]}
        pid = c.get(url+"/plans").json()["selected_plan_id"]
        purl = url+"/plans/"+pid
        plan = c.get(purl).json()["plan"]
        for theme in ("toy_storybook", "cinematic_story"):
            if plan["visual_system"] != theme:
                r = c.patch(purl+"/theme", json={"visual_system":theme,"expected_plan_revision":plan["revision"]})
                assert r.status_code == 200, r.text
            detail = c.get(purl).json()
            plan = detail["plan"]
            assert plan["basic_roles"] == {"block-002":"lead"}
            doc = BeautifulSoup(c.get(detail["preview_url"]).content, "html.parser")
            assert doc.select_one('[data-editor-block-ids="block-005"]').name == "p"
            if theme == "toy_storybook":
                assert doc.select_one('[data-editor-block-ids="block-002"]')["data-theme-layout"] == "lead"
            r = c.get(url+"/clipboard", params={"plan_id":pid,"plan_revision":plan["revision"],"content_revision":0},
                      headers={"X-Local-Intent":"local-operator"})
            assert r.status_code == 200, r.text
            text = BeautifulSoup(r.json()["html"], "html.parser").get_text()
            assert "星期一" in text and "写这篇的时候" in text and "行动清单" not in text


@pytest.mark.parametrize("roles, sections, field", [
    ([{"block_id":"block-099","role":"lead"}], [], "block_id"),
    ([{"block_id":"block-004","role":"conclusion"}], [], "role"),
    ([{"block_id":"block-002","role":"lead"}], [{"source_block_ids":["block-002"],
      "semantic_role":"plain_narrative","visual_priority":"low","component_intent":"plain","reasoning":"普通正文"}], "block_id"),
])
def test_bad_basic_binding_is_repairable_without_creating_a_plan(tmp_path, roles, sections, field):
    with TestClient(create_app(str(tmp_path/"article.db"))) as c:
        url, version = new_task(c)
        r = submit(c,url,version,basic_roles=roles,sections=sections)
        assert r.status_code == 422, r.text
        assert r.json()["error"]["details"]["issues"][0]["path"] == "editorial_brief.basic_roles[0]."+field
        assert c.get(url+"/plans").json()["plans"] == []
        fixed = submit(c,url,version)
        assert fixed.status_code == 202 and fixed.json()["accepted_decisions"]["basic_roles"] == {}


def test_published_brief_schema_supports_offline_examples_and_bound_live_contract(tmp_path):
    from jsonschema import Draft202012Validator

    schema = json.loads((ROOT / "contracts/editorial-brief-v0.1.schema.json").read_text(encoding="utf-8"))
    with TestClient(create_app(str(tmp_path / "schema.db"))) as client:
        url, _ = new_task(client)
        context = client.get(url + "/editorial-brief/context").json()["context"]
    live = context["json_schema"]
    binding = context["source_binding"]
    Draft202012Validator(schema["properties"].pop("source_binding")).validate(binding)
    assert live["properties"].pop("source_binding") == {"type": "string", "const": binding}
    live["required"].remove("source_binding")
    assert live == EditorialBrief.model_json_schema()
    assert {k:v for k,v in schema.items() if k not in {"$id","$schema"}} == EditorialBrief.model_json_schema()


def test_published_response_contract_accepts_a_real_decision_receipt(tmp_path):
    import yaml
    from jsonschema import Draft202012Validator
    from host_fixture import submit_fixture

    article = "# 校对稿\n\n准备一张纸。\n\n1. 写下日期\n2. 核对入口\n3. 保存文件"
    with TestClient(create_app(str(tmp_path / "receipt.db"))) as client:
        created = client.post("/api/v1/article-tasks", files={"markdown_file": ("test.md", article.encode(), "text/markdown")})
        task = created.json()["task"]
        result = submit_fixture(client, f'/api/v1/article-tasks/{task["id"]}', task["version"])
        assert result.status_code == 202, result.text
        receipt = result.json()["accepted_decisions"]
        assert [c["type"] for c in receipt["components"]] == ["logic_path"]
        assert {im["purpose"] for im in receipt["images"]} == {"structured_infographic", "atmosphere"}
        spec = yaml.safe_load((ROOT / "contracts/openapi-first-slice-v0.1.yaml").read_text(encoding="utf-8"))
        Draft202012Validator({"components": spec["components"], "$ref": "#/components/schemas/PlanGenerationAccepted"}).validate(result.json())
