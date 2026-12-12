"""A source upload retries one occurrence, never a filename or a whole article."""

from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from test_article_images import _png, illustrated  # noqa: F401 - shared fixture
from visual_director.image_provider import MockImageProvider
from visual_director.main import create_app


def _upload(client, task, block, color="orange", name="chair.png", **fields):
    return client.post(
        f'/api/v1/article-tasks/{task["id"]}/preflight/findings/source_image_requires_import/replace-asset',
        data={"expected_task_version": task["version"], "block_id": block, **fields},
        files={"image_file": (name, _png(color)["image_file"][1], "image/png")},
    )


@pytest.fixture
def originals(tmp_path):
    with TestClient(create_app(str(tmp_path / "retry.db"), image_provider=MockImageProvider())) as client:
        source = "# 两张图\n\n![](chair.png)\n\n对比。\n\n![](chair.png)"
        task = client.post("/api/v1/article-tasks", files={
            "markdown_file": ("note.md", source.encode(), "text/markdown")
        }).json()["task"]
        for block in ("block-002", "block-004"):
            result = _upload(client, task, block)
            assert result.status_code == 200, result.text
            task = result.json()["task"]
        yield client, task


def test_same_bytes_keep_both_occurrences_version_files_and_events(originals):
    client, task = originals
    repo = client.app.state.repository
    before = repo.list_preflight_asset_replacements(task["id"])
    assert [a["block_id"] for a in before] == ["block-002", "block-004"]
    assert before[0]["id"] != before[1]["id"]
    events = repo.list_audit_events(task["id"])
    files = set(repo.image_asset_dir.iterdir())
    invalid = _upload(client, task, "block-002", source_binding="wrong-article")
    assert invalid.status_code == 409 and invalid.json()["error"]["code"] == "version_conflict"
    for block, name in (("block-002", "chair.png"), ("block-004", "renamed.png")):
        retry = _upload(client, task, block, name=name)
        assert retry.status_code == 200, retry.text
        assert retry.json()["task"] == task
    assert repo.list_preflight_asset_replacements(task["id"]) == before
    assert repo.list_audit_events(task["id"]) == events
    assert set(repo.image_asset_dir.iterdir()) == files


@pytest.mark.parametrize("change", ["missing", "corrupt", "new_bytes"])
def test_retry_repairs_or_updates_only_the_target_block(originals, change):
    client, task = originals
    repo = client.app.state.repository
    first, second = repo.list_preflight_asset_replacements(task["id"])
    path, _ = repo.get_preflight_asset(first["id"])
    if change == "missing":
        path.unlink()
    elif change == "corrupt":
        damaged = bytearray(path.read_bytes())
        damaged[len(damaged) // 2] ^= 1
        path.write_bytes(damaged)
    color = "green" if change == "new_bytes" else "orange"
    result = _upload(client, task, "block-002", color)
    assert result.status_code == 200, result.text
    assert result.json()["task"]["version"] == task["version"] + 1
    replaced, unchanged = repo.list_preflight_asset_replacements(task["id"])
    assert unchanged == second and replaced["id"] != first["id"]
    assert client.get(replaced["content_url"]).content == _png(color)["image_file"][1]
    assert client.get(second["content_url"]).content == _png("orange")["image_file"][1]


@pytest.mark.parametrize("format_name", ["PNG", "JPEG"])
def test_damaged_upload_preserves_valid_source_and_version(originals, format_name):
    client, task = originals
    repo = client.app.state.repository
    url = f'/api/v1/article-tasks/{task["id"]}'
    before = repo.list_preflight_asset_replacements(task["id"])
    stream = BytesIO()
    Image.new("RGB", (480, 360), "green").save(stream, format_name)
    damaged = bytearray(stream.getvalue())
    if format_name == "PNG":
        chunk = damaged.index(b"IDAT")
        length = int.from_bytes(damaged[chunk - 4:chunk], "big")
        damaged[chunk + 4 + length] ^= 1  # Corrupt only the IDAT checksum.
    else:
        del damaged[-100:]
        with Image.open(BytesIO(damaged)) as image:
            image.verify()  # The JPEG header still passes.
        with Image.open(BytesIO(damaged)) as image, pytest.raises(OSError):
            image.load()
    binding = client.get(url + "/editorial-brief/context").json()["context"]["source_binding"]
    ext = format_name.lower()
    result = client.post(
        url + "/preflight/findings/source_image_requires_import/replace-asset",
        data={"expected_task_version": task["version"], "block_id": "block-002", "source_binding": binding},
        files={"image_file": (f"chair.{ext}", bytes(damaged), f"image/{ext}")},
    )
    assert result.status_code == 422, result.text
    assert result.json()["error"]["code"] == "invalid_image"
    assert client.get(url).json()["task"]["version"] == task["version"]
    assert repo.list_preflight_asset_replacements(task["id"]) == before
    assert client.get(before[0]["content_url"]).content == _png("orange")["image_file"][1]


def test_retry_respects_other_writers_and_freeze(illustrated):
    client, artifact, _, _, _, freeze = illustrated
    repo = client.app.state.repository
    task_id = repo.get_artifact_record(artifact)["task_id"]
    url = f"/api/v1/article-tasks/{task_id}"
    task = client.get(url).json()["task"]
    adopted = repo.list_image_slot_states(task_id, task["selected_plan_id"])
    with TestClient(create_app(repo.database_path, image_provider=MockImageProvider())) as author:
        changed = _upload(author, task, "block-003", "green")
        assert changed.status_code == 200, changed.text
        before = repo.list_preflight_asset_replacements(task_id)
        stale = _upload(client, task, "block-003")
        assert stale.status_code == 409 and stale.json()["error"]["code"] == "version_conflict"
        frozen = freeze()
        assert frozen.status_code == 201, frozen.text
        for color in ("green", "orange"):
            locked = _upload(author, frozen.json()["task"], "block-003", color)
            assert locked.status_code == 409 and locked.json()["error"]["code"] == "publication_revision_locked"
        assert repo.list_preflight_asset_replacements(task_id) == before
        assert repo.list_image_slot_states(task_id, task["selected_plan_id"]) == adopted


def test_upload_receipt_stops_at_its_own_commit(originals, monkeypatch):
    client, task = originals
    repo = client.app.state.repository
    url = f'/api/v1/article-tasks/{task["id"]}'
    with TestClient(create_app(repo.database_path, image_provider=MockImageProvider())) as author:
        def after_commit():
            committed = author.get(url).json()["task"]
            changed = _upload(author, committed, "block-004", "blue")
            assert changed.status_code == 200, changed.text

        monkeypatch.setattr(repo, "retry_asset_cleanup", after_commit)
        binding = client.get(url + "/editorial-brief/context").json()["context"]["source_binding"]
        receipt = _upload(client, task, "block-002", "green", source_binding=binding)
        assert receipt.status_code == 200, receipt.text
        assert receipt.json()["version"] == task["version"] + 1
        assert author.get(url).json()["task"]["version"] == task["version"] + 2
