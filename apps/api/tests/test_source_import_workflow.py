"""Real CLI → isolated HTTP service → preview and clipboard, with only supplied originals."""
import base64
import json
import os
import threading
import time
from io import BytesIO
from unittest.mock import Mock
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pytest
import uvicorn
from bs4 import BeautifulSoup
from PIL import Image

from visual_director import cli


def animated_gif(size=(480, 360)):
    output = BytesIO()
    Image.new("RGB", size, "orange").save(
        output, "GIF", save_all=True, append_images=[Image.new("RGB", size, "blue")],
        duration=[90, 1330], loop=0,
    )
    return output.getvalue()


@pytest.fixture
def service(tmp_path, monkeypatch, capsys):
    for key in list(os.environ):
        if key.startswith(("VISUAL_DIRECTOR_", "WECHAT_", "OPENAI_", "GEMINI_")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("VISUAL_DIRECTOR_HOME", str(tmp_path / "runtime"))
    monkeypatch.setenv("VISUAL_DIRECTOR_DB", str(tmp_path / "isolated.db"))
    monkeypatch.setenv("VISUAL_DIRECTOR_ENV_FILE", str(tmp_path / "isolated.env"))
    monkeypatch.setenv("VISUAL_DIRECTOR_THEME_PACK_DIR", str(tmp_path / "themes"))
    monkeypatch.setenv("VISUAL_DIRECTOR_IMAGE_PROVIDER", "manual")
    from visual_director.main import create_app
    app = create_app()
    assert app.state.image_provider.provider == "manual"
    generate = Mock(side_effect=AssertionError("Originals must not trigger generation"))
    monkeypatch.setattr(app.state.image_provider, "generate", generate)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            assert thread.is_alive() and time.monotonic() < deadline
            time.sleep(0.02)
        web = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"

        def task(*args, exit_code=0):
            code = cli.run(["task", *args, "--api-base", web + "/api/v1", "--web-base", web, "--json"])
            result = json.loads(capsys.readouterr().out)
            assert code == exit_code, result
            assert result["ok"] is (exit_code == 0)
            return result

        def get(path, **params):
            url = web + path + ("?" + urlencode(params) if params else "")
            with urlopen(Request(url, headers={"X-Local-Intent": "local-operator"}), timeout=10) as response:
                return response.read()

        yield task, get
        generate.assert_not_called()
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        app.state.repository.connection.close()


def _check_delivery(get, task_id, originals):
    url = f"/api/v1/article-tasks/{task_id}"
    plan, = json.loads(get(url + "/plans"))["plans"]
    assert json.loads(get(f'{url}/plans/{plan["id"]}/image-slots'))["items"] == []
    preview = get(plan["preview_url"]).decode()
    copy = json.loads(get(url + "/clipboard", plan_id=plan["id"], plan_revision=plan["revision"],
                          content_revision=0))["html"]
    for markup in (preview, copy):
        main = BeautifulSoup(markup, "html.parser").main
        order = ["天亮了。", "早晨", "天暗了。", "傍晚"]
        assert [s for s in main.stripped_strings if s in order] == order
        anchors = main.select(".source-image-anchor, .image-slot-anchor")
        assert [(a["id"], a.get_text(strip=True)) for a in anchors] == [("block-003", "早晨"), ("block-005", "傍晚")]
        for anchor, original in zip(anchors, originals, strict=True):
            img, = anchor.select("img")
            src = img["src"]
            if original.suffix.lower() == ".gif" and markup == copy:
                assert src.startswith("data:image/gif;base64,")
            data = base64.b64decode(src.partition(",")[2]) if src.startswith("data:") else get(src)
            assert data == original.read_bytes()


@pytest.mark.parametrize("case", ["two_files", "supply_missing", "one_file_twice", "gif_twice"])
def test_import_originals_then_submit_the_same_brief(service, tmp_path, case):
    from test_agent_image_authority import authored_brief
    task, get = service
    first, second = tmp_path / "早晨.png", tmp_path / "傍晚.png"
    Image.new("RGB", (480, 360), "orange").save(first)
    Image.new("RGB", (480, 360), "blue").save(second)
    if case == "one_file_twice":
        second = first
    elif case == "gif_twice":
        first = second = tmp_path / "灯光秀.GIF"
        first.write_bytes(animated_gif())
    article = tmp_path / "article.md"
    source = f"# 一日两景\n\n天亮了。\n\n![早晨]({first.name})\n\n天暗了。\n\n![傍晚]({second.name})"
    article.write_text(source, encoding="utf-8")
    task_id = task("create", "--file", str(article), "--no-start")["task_id"]
    read = task("context", task_id)
    version = read["expected_task_version"]
    binding = read["context"]["source_binding"]
    brief = authored_brief([])
    brief["source_binding"] = binding
    brief["article"]["article_type"] = read["context"]["planner_input"]["requested_article_type"]
    brief_file = tmp_path / "brief.json"
    brief_file.write_text(json.dumps(brief), encoding="utf-8")

    def upload(*files, expect):
        nonlocal version
        args = [arg for block, path in files for arg in ("--source", block, str(path))]
        result = task("import-sources", task_id, "--source-binding", binding,
                      "--expected-task-version", str(version), *args, exit_code=5 if "missing" in expect else 0)
        assert [(item["block_id"], item["status"]) for item in result["items"]] == [
            ("block-003", expect[0]), ("block-005", expect[1]),
        ]
        assert result["summary"] == {
            "discovered": 2, "succeeded": len(files), "failed": 0, "missing": expect.count("missing"),
            "unchanged": expect.count("unchanged"), "already_present": expect.count("already_present"),
        }
        assert result["expected_task_version"] == version + expect.count("imported") + expect.count("replaced")
        version = result["expected_task_version"]

    def submit():
        ready = task("plan", task_id, "--brief", str(brief_file), "--expected-task-version", str(version), "--no-start")
        assert ready["status"] == "plan_selected"

    morning, evening = ("block-003", first), ("block-005", second)
    if case == "supply_missing":
        # The second file is already beside the manuscript, but has not been supplied.
        upload(morning, expect=("imported", "missing"))
        submit()
        current = task("context", task_id)
        assert current["context"]["source_binding"] == binding
        version = current["expected_task_version"]
        upload(evening, expect=("already_present", "imported"))
    else:
        upload(evening, morning, expect=("imported", "imported"))
    upload(morning, evening, expect=("unchanged", "unchanged"))
    if case == "two_files":
        Image.new("RGB", (480, 360), "green").save(first)
        upload(morning, expect=("replaced", "already_present"))
    if case != "supply_missing":
        submit()
    _check_delivery(get, task_id, [first, second])
