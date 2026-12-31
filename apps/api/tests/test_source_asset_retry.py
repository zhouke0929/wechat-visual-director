"""A source upload retries one occurrence, never a filename or a whole article."""

from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from test_article_images import _png, illustrated  # noqa: F401 - shared fixture
from test_embedded_clipboard import motion_bytes
from test_source_import_workflow import animated_gif
from visual_director import image_import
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


def test_gif_type_from_bytes_for_body_only(originals):
    client, task = originals
    url = f'/api/v1/article-tasks/{task["id"]}/preflight/findings'
    source = animated_gif()
    files = {"image_file": ("still.jpg", source, "image/jpeg")}
    data = {"expected_task_version": task["version"]}
    cover = client.post(url + "/missing_cover/replace-asset", data=data, files=files)
    assert cover.status_code == 415 and cover.json()["error"]["code"] == "unsupported_image_type"
    replaced = client.post(url + "/source_image_requires_import/replace-asset",
                           data={**data, "block_id": "block-002"}, files=files)
    assert replaced.status_code == 200, replaced.text
    asset, _ = client.app.state.repository.list_preflight_asset_replacements(task["id"])
    stored = client.get(asset["content_url"])
    assert stored.headers["content-type"] == "image/gif" and stored.content == source


@pytest.mark.parametrize("still,animated", [("PNG", "PNG"), ("WEBP", "WEBP"), ("JPEG", "GIF")])
def test_animation_cannot_replace_existing_static_cover(originals, still, animated):
    client, task = originals
    repo = client.app.state.repository
    url = f'/api/v1/article-tasks/{task["id"]}/preflight/findings'
    cover_url = url + "/missing_cover/replace-asset"
    original = BytesIO()
    Image.new("RGB", (480, 360), "green").save(original, still)
    saved = client.post(cover_url, data={"expected_task_version": task["version"]},
                        files={"image_file": (f"static.{still.lower()}", original.getvalue(), f"image/{still.lower()}")})
    assert saved.status_code == 200, saved.text
    version = saved.json()["task"]["version"]
    before = repo.list_preflight_asset_replacements(task["id"])
    cover = next(a for a in before if a["asset_role"] == "cover")
    motion = motion_bytes(animated, ["red", "blue"])
    files = {"image_file": ("still.jpg", motion, "image/jpeg")}
    rejected = client.post(cover_url, data={"expected_task_version": version}, files=files)
    assert rejected.status_code == 415 and rejected.json()["error"]["code"] == "unsupported_image_type"
    assert repo.get_task(task["id"])["version"] == version
    assert repo.list_preflight_asset_replacements(task["id"]) == before
    assert client.get(cover["content_url"]).content == original.getvalue()
    if animated == "WEBP":
        body = client.post(url + "/source_image_requires_import/replace-asset",
                           data={"expected_task_version": version, "block_id": "block-002"}, files=files)
        assert body.status_code == 200, body.text
        asset = next(a for a in repo.list_preflight_asset_replacements(task["id"]) if a["block_id"] == "block-002")
        assert asset["content_type"] == "image/webp" and client.get(asset["content_url"]).content == motion


@pytest.mark.parametrize("control", ["21f903000a0000", "21f905000a00000000", "21f904000a0000010000"])
def test_rejects_invalid_second_graphic_control_extension(control):
    gif = animated_gif()
    offset = gif.rindex(b"!\xf9\x04")
    damaged = gif[:offset] + bytes.fromhex(control) + gif[offset + 8:]
    with pytest.raises(image_import.ImageImportError) as rejected:
        image_import.inspect_upload(damaged, allow_gif=True)
    assert rejected.value.code == "invalid_image"


@pytest.mark.parametrize("damage,code", [
    ("truncated", "invalid_image"), ("bad_second_frame", "invalid_image"),
    ("invalid_extent", "invalid_image"),
    ("too_small", "image_too_small"), ("oversized_canvas", "image_too_large"),
    ("frame_count", "image_too_large"), ("pixel_budget", "image_too_large"),
])
def test_gif_validation_protects_existing_source(originals, damage, code, monkeypatch):
    client, task = originals
    repo = client.app.state.repository
    before = repo.list_preflight_asset_replacements(task["id"])
    content = bytearray(animated_gif((320, 180) if damage == "too_small" else (480, 360)))
    if damage == "truncated":
        del content[-30:]
    elif damage == "invalid_extent":
        descriptor = content.rindex(b"!\xf9\x04") + 8
        content[descriptor + 5:descriptor + 9] = b"\xff" * 4
    elif damage == "bad_second_frame":
        # Keep all block lengths and the trailer intact. Only decoding the
        # second frame can reveal the corrupted compressed payload.
        extension = content.rindex(b"!\xf9\x04")
        descriptor = extension + 8
        flags = content[descriptor + 9]
        palette = 3 << ((flags & 7) + 1) if flags & 128 else 0
        offset = descriptor + 11 + palette
        while size := content[offset]:
            content[offset + 1:offset + 1 + size] = bytes(size)
            offset += size + 1
        with Image.open(BytesIO(content)) as preview:
            preview.load()
    elif damage == "oversized_canvas":
        content[6:10] = b"\xff" * 4
    elif damage == "frame_count":
        monkeypatch.setattr(image_import, "MAX_GIF_FRAMES", 1)
    elif damage == "pixel_budget":
        monkeypatch.setattr(image_import, "MAX_GIF_TOTAL_PIXELS", 480 * 360)
    result = client.post(
        f'/api/v1/article-tasks/{task["id"]}/preflight/findings/source_image_requires_import/replace-asset',
        data={"expected_task_version": task["version"], "block_id": "block-002"},
        files={"image_file": ("bad.gif", bytes(content), "image/gif")},
    )
    assert result.status_code in (413, 422) and result.json()["error"]["code"] == code
    assert repo.get_task(task["id"])["version"] == task["version"]
    assert repo.list_preflight_asset_replacements(task["id"]) == before
    assert client.get(before[0]["content_url"]).content == _png("orange")["image_file"][1]


def test_manual_gif_replacement_preserves_bytes_and_rejects_bad_retry(illustrated):
    client, artifact, *_ = illustrated
    repo = client.app.state.repository
    task_id = repo.get_artifact_record(artifact)["task_id"]
    plan_id = repo.get_task(task_id)["selected_plan_id"]
    url = f"/api/v1/article-tasks/{task_id}/plans/{plan_id}/image-slots"
    slot = client.get(url).json()["items"][0]
    replace = f'{url}/{slot["image_slot_id"]}/replace'
    gif = animated_gif()
    result = client.post(replace, data={"expected_image_revision": slot["state"]["image_revision"]},
                         files={"image_file": ("take.gif", gif, "image/gif")})
    assert result.status_code == 200, result.text
    state = result.json()["image_slot"]
    path, mime = repo.get_image_candidate_asset(state["selected_candidate_id"])
    assert mime == "image/gif" and path.suffix == ".gif" and path.read_bytes() == gif
    damaged = client.post(replace, data={"expected_image_revision": state["image_revision"]},
                          files={"image_file": ("take.gif", gif[:-1], "image/gif")})
    assert damaged.status_code == 422
    assert client.get(url).json()["items"][0]["state"]["selected_candidate_id"] == state["selected_candidate_id"]
    # Deliberately reusing the body picture for a cover still creates a
    # separate, static PNG; the body candidate remains animated.
    sources = client.get(f"/api/v1/article-tasks/{task_id}/plans/{plan_id}/cover-candidates").json()["reuse_sources"]
    assert next(s for s in sources if s["source_id"] == state["selected_candidate_id"])["is_gif"]
    reused = client.post(
        f"/api/v1/article-tasks/{task_id}/plans/{plan_id}/cover-candidates/reuse",
        json={"expected_task_version": repo.get_task(task_id)["version"], "source_type": "accepted_body_image",
              "source_id": state["selected_candidate_id"]},
    )
    assert reused.status_code == 200, reused.text
    cover = client.get(reused.json()["candidate"]["content_url"])
    assert cover.headers["content-type"] == "image/png"
    with Image.open(BytesIO(cover.content)) as image:
        assert image.format == "PNG" and image.n_frames == 1
    assert path.read_bytes() == gif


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
