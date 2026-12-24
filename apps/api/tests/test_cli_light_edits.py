"""Opt in at creation; only an authorized first planning context permits edits."""
import hashlib
import json

from jsonschema import Draft202012Validator

from visual_director import cli
from visual_director.editorial_brief import EditorialBrief
from visual_director.parser import parse_markdown
from visual_director.text_planner import TextPlannerRequest, build_host_agent_planner_context


ARTICLE = "# 出门\n\n我先是把窗户给关上了。\n"


def test_doctor_does_not_assume_an_older_service_supports_edits(monkeypatch, capsys):
    health = {"status": "ok", "task_workflow_contract_version": cli.TASK_WORKFLOW_CONTRACT_VERSION}
    monkeypatch.setattr(cli, "_probe_json", lambda url, **kwargs: health if url.endswith("/health") else {})
    monkeypatch.setattr(cli, "_probe_web", lambda url: True)
    monkeypatch.setattr(cli, "_probe_http", lambda url: True)

    def advertised():
        cli.run(["doctor", "--json"])
        return json.loads(capsys.readouterr().out)["capabilities"]["host_light_edits"]

    assert advertised() is False
    health["host_light_edits"] = True
    assert advertised() is True
    health["task_workflow_contract_version"] = "old"
    assert advertised() is False


def test_create_preserves_the_original_upload_and_separates_retries(tmp_path, monkeypatch, capsys):
    path = tmp_path / "walk.md"
    path.write_bytes(ARTICLE.encode())
    requests = []

    def fake_request(method, url, **kwargs):
        assert method == "POST" and url.endswith("/article-tasks")
        requests.append((kwargs["body"], kwargs["headers"]["Idempotency-Key"]))
        # A service without light-edit support still returns a usable preflight.
        return {"task": {"id": "walk", "status": "created"},
                "input_summary": {"preflight_report": {"planning_allowed": True}}}

    monkeypatch.setattr(cli, "_request_json", fake_request)
    monkeypatch.setattr(cli, "_ensure_services", lambda *args, **kwargs: {})

    def create(*options):
        assert cli.run(["task", "create", "--file", str(path), "--json", *options]) == 0
        assert json.loads(capsys.readouterr().out)["next_action"] == "generate_editorial_brief"
        body, key = requests[-1]
        assert ARTICLE.encode() in body
        assert (b'name="allow_light_edits"\r\n\r\ntrue\r\n' in body) == ("--allow-light-edits" in options)
        return key

    original = create()
    assert original == "cli-task-" + hashlib.sha256(ARTICLE.encode() + b"\0default\0auto").hexdigest()
    assert b"allow_light_edits" not in requests[-1][0]
    editable = create("--allow-light-edits")
    assert editable != original
    assert create("--allow-light-edits") == editable
    assert create() == original
    assert create("--allow-light-edits", "--idempotency-key", "explicit") == "explicit"
    assert path.read_bytes() == ARTICLE.encode()


def walk_brief(context):
    block = context["planner_input"]["article"]["blocks"][1]
    return {
        "source_binding": context["source_binding"], "schema_version": "editorial_brief.v0.1",
        "article": {"article_type": context["planner_input"]["requested_article_type"], "audience": ["读者"],
                    "reader_task": "读一段随笔", "narrative": "按原文顺序。"},
        "art_direction": {"tone": ["轻快"], "palette_roles": ["deep_navy", "warm_ivory"],
                          "style_family": "editorial_paper_cut", "avoid_recent_patterns": []},
        "sections": [], "image_intents": [], "facts_locked": True,
        "light_edits": [{"block_id": block["block_id"], "original": block["content"], "replacement": "我先关上了窗户。"}],
    }


def test_optional_edits_are_specific_to_this_host_context():
    request = TextPlannerRequest(parse_markdown(ARTICLE), "lively_growth", 5, [], {})
    active = build_host_agent_planner_context(request, source_binding="walk", allow_light_edits=True)
    locked = build_host_agent_planner_context(request, source_binding="walk")
    assert active["planner_input"] == locked["planner_input"]
    assert "light_edits" not in locked["json_schema"]["properties"]
    assert "light_edits" not in EditorialBrief.model_json_schema()["properties"]
    brief = walk_brief(active)
    edit, = brief.pop("light_edits")
    validator = Draft202012Validator(active["json_schema"])
    validator.validate(brief)
    validator.validate({**brief, "light_edits": []})
    validator.validate({**brief, "light_edits": [edit]})
    assert not Draft202012Validator(locked["json_schema"]).is_valid({**brief, "light_edits": [edit]})
    assert not validator.is_valid({**brief, "source_binding": "another", "light_edits": [edit]})
    for invalid in ([edit] * 6, [{**edit, "replacement": "长" * 181}], [{**edit, "html": "<p>"}],
                    [{"block_id": edit["block_id"], "replacement": "改句。"}]):
        assert not validator.is_valid({**brief, "light_edits": invalid})


def test_cli_handoff_only_edits_the_authorized_task(tmp_path, monkeypatch, capsys):
    from fastapi.testclient import TestClient
    from visual_director.main import create_app

    path, plan = tmp_path / "walk.md", tmp_path / "brief.json"
    path.write_bytes(ARTICLE.encode())
    with TestClient(create_app(str(tmp_path / "isolated.db"))) as client:
        def transport(method, url, **kwargs):
            response = client.request(method, url, content=kwargs.get("body"), headers=kwargs.get("headers"))
            response.raise_for_status()
            return response.json()

        monkeypatch.setattr(cli, "_request_json", transport)
        monkeypatch.setattr(cli, "_probe_json", lambda *args, **kwargs: client.get("/health").json())

        def task(*args):
            assert cli.run(["task", *args, "--api-base", "/api/v1", "--json"]) == 0
            return json.loads(capsys.readouterr().out)

        create = ["create", "--file", str(path), "--no-start"]
        editable = task(*create, "--allow-light-edits")["task_id"]
        context = task("context", editable)
        brief = walk_brief(context["context"])
        Draft202012Validator(context["context"]["json_schema"]).validate(brief)
        plan.write_text(json.dumps(brief), encoding="utf-8")
        result = task("plan", editable, "--no-start", "--brief", str(plan),
                      "--expected-task-version", str(context["expected_task_version"]))
        assert result["accepted_decisions"]["light_edit_count"] == 1
        assert task(*create, "--allow-light-edits")["review_url"] == result["review_url"]
        after = task("context", editable)["context"]
        assert after["planner_input"]["article"]["blocks"][1]["content"] == "我先关上了窗户。"
        assert "light_edits" not in after["json_schema"]["properties"]
        original = task(*create)["task_id"]
        assert original != editable
        before = task("context", original)["context"]
        assert "light_edits" not in before["json_schema"]["properties"]
        assert before["planner_input"]["article"]["blocks"] == context["context"]["planner_input"]["article"]["blocks"]
