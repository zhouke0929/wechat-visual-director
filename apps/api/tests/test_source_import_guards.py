"""Guard the boundary between an untrusted article and explicit local files."""

import json

import pytest

from test_article_images import _png, illustrated  # noqa: F401 - planned article
from test_source_asset_retry import originals  # noqa: F401 - isolated workbench
from test_source_import_workflow import service  # noqa: F401 - real CLI and HTTP
from visual_director import cli


def test_body_edit_invalidates_old_upload_even_when_task_version_stays_the_same(illustrated):
    client, artifact, *_ = illustrated
    repo = client.app.state.repository
    task_id = repo.get_artifact_record(artifact)["task_id"]
    before = repo.list_preflight_asset_replacements(task_id)
    url = f"/api/v1/article-tasks/{task_id}"
    ctx = client.get(url + "/editorial-brief/context").json()
    editor = url + "/content-editor"
    changed = client.patch(editor, json={
        "expected_revision": client.get(editor).json()["revision"], "target": "block",
        "block_id": "block-007", "content": "收拾工具，留到下午拍照。",
    })
    assert changed.status_code == 200, changed.text
    assert repo.get_task(task_id)["version"] == ctx["expected_task_version"]
    stale = client.post(url + "/preflight/findings/source_image_requires_import/replace-asset",
                        data={"block_id": "block-003", "source_binding": ctx["context"]["source_binding"],
                              "expected_task_version": ctx["expected_task_version"]}, files=_png("blue"))
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "version_conflict"
    assert repo.list_preflight_asset_replacements(task_id) == before


def test_inventory_detects_missing_bytes_and_empty_binding_is_not_manual_upload(originals):
    client, task = originals
    repo = client.app.state.repository
    first, second = repo.list_preflight_asset_replacements(task["id"])
    url = f'/api/v1/article-tasks/{task["id"]}'
    bad = client.post(url + "/preflight/findings/source_image_requires_import/replace-asset",
                      data={"block_id": "block-002", "source_binding": "", "expected_task_version": task["version"]},
                      files=_png("blue"))
    assert bad.status_code == 422
    path, _ = repo.get_preflight_asset(first["id"])
    path.write_bytes(bytes(path.stat().st_size))
    ctx = client.get(url + "/editorial-brief/context").json()
    assert ctx["expected_task_version"] == task["version"]
    assert [i["asset_id"] for i in ctx["context"]["source_images"]] == [None, second["id"]]


@pytest.fixture
def pair(service, tmp_path):
    task, _ = service
    note = tmp_path / "article.md"
    note.write_text("# 双图记录\n\n![](a.jpg)\n\n对比。\n\n![](b.jpg)", encoding="utf-8")
    image = tmp_path / "明确提供的 原图.png"
    image.write_bytes(_png("green")["image_file"][1])
    task_id = task("create", "--file", str(note), "--no-start")["task_id"]
    ctx = task("context", task_id)
    version = ctx["expected_task_version"]
    binding = ctx["context"]["source_binding"]

    def submit(*files, rev=version, key=binding):
        return task("import-sources", task_id, "--source-binding", key, "--expected-task-version", str(rev),
                    *(arg for block, path in files for arg in ("--source", block, str(path))), exit_code=5)

    return submit, image, version, lambda: task("context", task_id)


def test_mapping_is_checked_before_writing_any_file(pair):
    submit, image, version, read = pair
    first = "block-002", image
    assert submit(first, first)["error"]["code"] == "invalid_source_mapping"
    assert submit(first, ("block-003", image))["error"]["code"] == "invalid_source_mapping"
    assert submit(first, rev=version - 1)["error"]["code"] == "version_conflict"
    assert submit(first, key="another-task")["error"]["code"] == "version_conflict"
    assert read()["expected_task_version"] == version


def test_bad_file_does_not_block_independent_original_or_expose_paths(pair, tmp_path):
    submit, image, version, read = pair
    broken = tmp_path / "私人路径.png"
    broken.write_bytes(b"not an image")
    result = submit(("block-002", broken), ("block-004", image))
    assert "私人路径" not in json.dumps(result, ensure_ascii=False)
    assert [i["status"] for i in result["items"]] == ["failed", "imported"]
    assert result["items"][0]["code"] == "invalid_image"
    assert result["summary"]["failed"] == result["summary"]["succeeded"] == 1
    assert read()["expected_task_version"] == result["expected_task_version"] == version + 1


@pytest.mark.parametrize("failure", ["interrupted", "wrong_version"])
def test_ambiguous_commit_stops_before_next_write(pair, monkeypatch, failure):
    submit, image, version, read = pair
    request = cli._request_json

    def lose_receipt(method, url, **kwargs):
        result = request(method, url, **kwargs)
        if method == "POST":
            if failure == "interrupted":
                raise ConnectionResetError
            result["version"] += 1
        return result

    monkeypatch.setattr(cli, "_request_json", lose_receipt)
    result = submit(("block-002", image), ("block-004", image))
    assert result["next_action"] == "refresh_context"
    assert result["items"][1]["code"] == "not_attempted"
    fresh = read()
    assert fresh["expected_task_version"] == version + 1
    assert [bool(s["asset_id"]) for s in fresh["context"]["source_images"]] == [True, False]
