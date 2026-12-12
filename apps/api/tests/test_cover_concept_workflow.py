"""Cover-only changes never replan the article or implicitly generate/select a picture."""
import json

from fastapi.testclient import TestClient

from host_fixture import bind_brief
from test_api_workflow import _png_bytes
from test_cover_concept_contract import make_brief
from visual_director import cli
from visual_director.image_provider import ManualImageProvider
from visual_director.main import create_app


CASES = [
    ("夹在纸里的叶子已经拿走，纸上却还留着一整片凸起的叶脉。",
     "一张摊开的纸上没有叶子，斜光却把凸起的主脉和细细分叉的侧脉照得清清楚楚。"),
    ("水沿着蜡笔画过的弧线分开，一滴也没有进到弧线围住的地方。",
     "俯看纸面，一股水碰上蜡笔弧线后沿外缘向两侧分流，弧线围住的纸面仍是干的。"),
]


def setup_article(c, case, *, with_concept):
    quote, scene = case
    concept = {"source_refs": [{"block_id": "block-003", "quote": quote}], "scene": scene}
    md = f"# 雨后再试一次\n\n雨停后，我们把昨日的两份样本放回桌上，记下这次的变化。\n\n{quote}\n\n![观察截图](./sample.png)"
    task = c.post("/api/v1/article-tasks", files={"markdown_file": ("note.md", md.encode(), "text/markdown")}).json()["task"]
    url = f"/api/v1/article-tasks/{task['id']}"
    up = c.post(url+"/preflight/findings/source_image_requires_import/replace-asset",
                data={"expected_task_version": task["version"], "block_id": "block-004"},
                files={"image_file": ("sample.png", _png_bytes(), "image/png")})
    assert up.status_code == 200, up.text
    brief = make_brief(**({"cover_concept": concept} if with_concept else {}))
    result = c.post(url+"/generate-plans", json={"mode":"start", "expected_task_version":up.json()["task"]["version"],
                                               "editorial_brief": bind_brief(c, url, brief)})
    assert result.status_code == 202, result.text
    accepted = result.json()["accepted_decisions"]
    assert accepted["images"] == []
    assert accepted.get("cover_concept") == (concept if with_concept else None)
    p = c.get(url+"/plans").json()["plans"][0]
    plan_url = url+"/plans/"+p["id"]
    if p["visual_system"] != "toy_storybook":
        switch = c.patch(plan_url+"/theme", json={"visual_system":"toy_storybook", "expected_plan_revision":p["revision"]})
        assert switch.status_code == 200, switch.text
    return url, plan_url, concept


def test_same_title_same_theme_source_images_different_findings(tmp_path):
    with TestClient(create_app(str(tmp_path/"pair.db"), image_provider=ManualImageProvider())) as c:
        prompts = []
        for case in CASES:
            _, plan_url, concept = setup_article(c, case, with_concept=True)
            ws = c.get(plan_url+"/cover-candidates").json()
            assert len(ws["reuse_sources"]) == 1 and ws["candidates"] == [] and ws["selected_cover"] is None
            ctx = c.get(plan_url+"/host-image-context?asset_type=all").json()
            req, = ctx["requests"]
            assert req["asset_type"] == "cover" and ctx["visual_system"] == "toy_storybook"
            assert concept["scene"] in req["prompt"] and case[0] not in req["prompt"]
            prompts.append(req["prompt"])
        assert prompts[0] != prompts[1]


def test_author_can_emphasize_the_source_without_losing_the_cover_request(tmp_path):
    with TestClient(create_app(str(tmp_path/"emphasis.db"), image_provider=ManualImageProvider())) as c:
        url, plan_url, _ = setup_article(c, CASES[0], with_concept=True)
        context = plan_url+"/host-image-context?asset_type=cover"
        old = c.get(context).json()["requests"][0]
        editor = c.get(url+"/content-editor").json()
        edit = c.patch(url+"/content-editor", json={
            "target":"block", "block_id":"block-003", "expected_revision":editor["revision"],
            "content":CASES[0][0].replace("凸起的叶脉", "**凸起的叶脉**"),
        })
        assert edit.status_code == 200, edit.text
        after = c.get(context).json()
        assert after["blocked_targets"] == [] and after["requests"][0]["request_id"] == old["request_id"]


def test_host_can_change_just_the_idea_on_an_old_article(tmp_path, monkeypatch):
    with TestClient(create_app(str(tmp_path/"old.db"), image_provider=ManualImageProvider())) as c:
        url, plan_url, concept = setup_article(c, CASES[0], with_concept=False)
        old = c.get(plan_url).json()["plan"]
        def request():
            return c.get(plan_url+"/host-image-context?asset_type=cover").json()["requests"][0]
        def upload(req):
            return c.post(plan_url+"/cover-candidates/host-import",
                data={k:req[k] for k in ("request_id","expected_plan_revision","expected_cover_candidate_count")},
                files={"image_file":("cover.png",_png_bytes(),"image/png")})
        assert "cover_concept" not in old and concept["scene"] not in request()["prompt"]
        imported = upload(request())
        assert imported.status_code == 200, imported.text
        cid = imported.json()["candidate"]["id"]
        selected = c.post(plan_url+f"/cover-candidates/{cid}/select", json={"expected_task_version":c.get(url).json()["task"]["version"]})
        assert selected.status_code == 200, selected.text
        sha = selected.json()["workspace"]["selected_cover"]["output_sha256"]
        pending = request()
        revision = pending["expected_plan_revision"]
        # Exercise the actual CLI parser, file input, API method and receipt, without starting a service.
        path = tmp_path/"idea.json"
        path.write_text(json.dumps(concept, ensure_ascii=False),encoding="utf-8")
        args = cli.build_parser().parse_args(["image","revise-cover",url.rsplit("/",1)[-1],"--plan-id",old["id"],
            "--expected-plan-revision",str(revision),"--file",str(path),"--json","--no-start"])
        args.api_base = "/api/v1"
        def transport(method, endpoint, **kwargs):
            r = c.request(method, endpoint, content=kwargs["body"], headers=kwargs["headers"])
            assert r.status_code == 200, r.text
            return r.json()
        monkeypatch.setattr(cli,"_request_json",transport)
        receipt = cli._revise_cover_concept(args)
        assert receipt["changed"] and not receipt["images_generated"]
        args.expected_plan_revision = receipt["plan_revision"]
        assert not cli._revise_cover_concept(args)["changed"]  # retry without new history
        new = c.get(plan_url).json()["plan"]
        assert new["preview_artifact_id"] == old["preview_artifact_id"]
        assert new["image_slots"] == old["image_slots"] and new["slots"] == old["slots"]
        assert upload(pending).status_code == 409
        assert concept["scene"] in request()["prompt"]
        ws = c.get(plan_url+"/cover-candidates").json()
        assert len(ws["candidates"]) == 1 and ws["selected_cover"]["output_sha256"] == sha
        assert ws["candidates"][0]["cover_concept_status"] == "previous"
        frozen = c.post(url+"/publication-revisions", headers={"Idempotency-Key":"freeze-idea"},
                        json={"expected_task_version":c.get(url).json()["task"]["version"]})
        assert frozen.status_code == 201, frozen.text
        deny = c.patch(plan_url+"/cover-concept",json={"expected_plan_revision":new["revision"],"cover_concept":concept})
        assert deny.status_code == 409 and c.get(plan_url).json()["plan"]["revision"] == new["revision"]
