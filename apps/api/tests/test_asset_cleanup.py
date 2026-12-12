"""Deletion is durable; retry only files still owned by the deleted task."""

import hashlib
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from test_api_workflow import _freeze_publication, _png_bytes, _prepare_publication_ready_task
from visual_director.image_provider import MockImageProvider
from visual_director.main import create_app


@pytest.fixture(autouse=True)
def isolated_runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("VISUAL_DIRECTOR_ENV_FILE", str(tmp_path / "isolated.env"))
    monkeypatch.setenv("VISUAL_DIRECTOR_THEME_PACK_DIR", str(tmp_path / "themes"))
    for key in ("WECHAT_APP_ID", "WECHAT_APP_SECRET"):
        monkeypatch.delenv(key, raising=False)


@contextmanager
def runtime(db):
    app = create_app(str(db), image_provider=MockImageProvider())
    repo = app.state.repository
    try:
        with TestClient(app) as client:
            yield client, repo
    finally:
        repo.connection.close()


def pending(repo):
    return {(row["revision_id"], row["filename"]): row["sha256"] for row in repo.connection.execute(
        "SELECT revision_id, filename, sha256 FROM pending_asset_cleanup"
    )}


def delete(client, *task_ids):
    response = client.post("/api/v1/article-tasks/batch-delete", json={"task_ids": list(task_ids)})
    assert response.status_code == 200, response.text
    assert set(response.json()["deleted_task_ids"]) == set(task_ids)
    return response.json()["asset_cleanup_warnings"]


def cover(repo, task):
    asset, = repo.list_preflight_asset_replacements(task["id"])
    return asset, repo.get_preflight_asset(asset["id"])[0]


def lock(monkeypatch, *paths):
    # Simulate Windows file-in-use independently of the runner OS.
    held = set(paths)
    unlink = Path.unlink

    def check(path, *args, **kwargs):
        if path in held:
            raise PermissionError("file in use")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", check)
    return held


def test_locked_files_survive_restart_then_clean_up_once(tmp_path, monkeypatch):
    db = tmp_path / "tasks.db"
    with runtime(db) as (client, repo):
        task, _ = _prepare_publication_ready_task(client)
        revision = _freeze_publication(client, task)["revision"]["id"]
        image, path = cover(repo, task)
        asset = repo.list_publication_assets(revision)[0]
        frozen = repo.get_publication_asset(asset["id"])[0]
        held = lock(monkeypatch, path, frozen)
        assert delete(client, task["id"])
        assert client.get("/api/v1/article-tasks/" + task["id"]).status_code == 404
        assert path.is_file() and frozen.is_file()
        expected = {("", path.name): image["output_sha256"], (revision, frozen.name): asset["output_sha256"]}
        assert pending(repo) == expected
    with runtime(db) as (_, repo):
        assert pending(repo) == expected
        assert repo.retry_asset_cleanup()
    held.clear()
    with runtime(db) as (_, repo):
        assert not path.exists() and not frozen.parent.exists()
        assert not pending(repo)
        assert repo.retry_asset_cleanup() == []


def test_equal_bytes_are_not_shared_paths(tmp_path):
    with runtime(tmp_path / "tasks.db") as (client, repo):
        first, _ = _prepare_publication_ready_task(client)
        second, _ = _prepare_publication_ready_task(client)
        _, a = cover(repo, first)
        retained, b = cover(repo, second)
        data = b.read_bytes()
        assert a != b and a.read_bytes() == data
        assert not delete(client, first["id"])
        assert not a.exists()
        assert client.get(retained["content_url"]).content == data


@pytest.mark.parametrize("when", ["already_shared", "reused_before_retry"])
def test_shared_output_or_raw_path_is_not_owned_exclusively(tmp_path, monkeypatch, when):
    with runtime(tmp_path / "tasks.db") as (client, repo):
        deleted, _ = _prepare_publication_ready_task(client)
        image, path = cover(repo, deleted)
        data = path.read_bytes()
        retained, plan = _prepare_publication_ready_task(client)
        url = f'/api/v1/article-tasks/{retained["id"]}/plans/{plan["id"]}/image-slots'
        slot = client.get(url).json()["items"][0]
        upload = client.post(
            f'{url}/{slot["image_slot_id"]}/replace',
            data={"expected_image_revision": slot["state"]["image_revision"]},
            files={"image_file": ("copy.png", data, "image/png")},
        )
        assert upload.status_code == 200, upload.text
        candidate = upload.json()["image_slot"]["selected_candidate_id"]
        # Simulate historical cross-task reuse. Modern imports normally copy the bytes.
        if when == "reused_before_retry":
            held = lock(monkeypatch, path)
            assert delete(client, deleted["id"])
            held.clear()
            column, endpoint = "raw_output", "raw-content"
        else:
            column, endpoint = "output", "content"
        with repo.connection:
            repo.connection.execute(
                f"UPDATE image_candidates SET {column}_filename = ?, {column}_sha256 = ? WHERE id = ?",
                (path.name, image["output_sha256"], candidate),
            )
        if when == "already_shared":
            delete(client, deleted["id"])
        else:
            repo.retry_asset_cleanup()
        assert path.is_file()
        assert client.get(f"/api/v1/image-candidates/{candidate}/{endpoint}").content == data


def test_locked_old_cover_does_not_turn_successful_replacement_into_an_error(tmp_path, monkeypatch):
    with runtime(tmp_path / "tasks.db") as (client, repo):
        task, _ = _prepare_publication_ready_task(client)
        image, path = cover(repo, task)
        held = lock(monkeypatch, path)
        new_cover = _png_bytes(1080, 864, color=(40, 180, 90))
        response = client.post(
            f'/api/v1/article-tasks/{task["id"]}/preflight/findings/missing_cover/replace-asset',
            data={"expected_task_version": task["version"]},
            files={"image_file": ("new.png", new_cover, "image/png")},
        )
        assert response.status_code == 200, response.text
        assert pending(repo) == {("", path.name): image["output_sha256"]}
        held.clear()
        assert repo.retry_asset_cleanup() == []
        assert not path.exists()
        assert cover(repo, task)[1].read_bytes() == new_cover


def test_changed_file_is_not_deleted_by_retry(tmp_path, monkeypatch):
    with runtime(tmp_path / "tasks.db") as (client, repo):
        task, _ = _prepare_publication_ready_task(client)
        image, path = cover(repo, task)
        held = lock(monkeypatch, path)
        assert delete(client, task["id"])
        held.clear()
        replacement = _png_bytes(color=(120, 10, 20))
        path.write_bytes(replacement)
        assert repo.retry_asset_cleanup()
        assert path.read_bytes() == replacement
        assert pending(repo)[("", path.name)] == image["output_sha256"]
        path.unlink()  # Manual cleanup between retries.
        assert repo.retry_asset_cleanup() == []
        assert not pending(repo)


def test_untracked_file_in_frozen_directory_is_not_deleted(tmp_path):
    with runtime(tmp_path / "tasks.db") as (client, repo):
        task, _ = _prepare_publication_ready_task(client)
        revision = _freeze_publication(client, task)["revision"]["id"]
        directory = repo.publication_asset_dir / revision
        note = directory / "author-note.txt"
        note.write_text("不属于交付包", encoding="utf-8")
        delete(client, task["id"])
        assert list(directory.iterdir()) == [note]
        assert note.read_text(encoding="utf-8") == "不属于交付包"


def test_pending_path_cannot_point_outside_managed_roots(tmp_path):
    with runtime(tmp_path / "tasks.db") as (_, repo):
        note = tmp_path / "private.png"
        data = _png_bytes()
        note.write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        with repo.connection:
            repo.connection.executemany(
                "INSERT INTO pending_asset_cleanup (revision_id, filename, sha256) VALUES (?, ?, ?)",
                [("", "../private.png", digest), ("..", "private.png", digest)],
            )
        assert repo.retry_asset_cleanup()
        assert note.read_bytes() == data


@pytest.mark.parametrize("status", ["running", "unknown"])
def test_blocked_batch_keeps_all_records_and_files(tmp_path, monkeypatch, status):
    monkeypatch.setenv("VISUAL_DIRECTOR_ENABLE_MOCK_FAILURES", "1")
    with runtime(tmp_path / "tasks.db") as (client, repo):
        first, _ = _prepare_publication_ready_task(client)
        second, _ = _prepare_publication_ready_task(client)
        frozen = _freeze_publication(client, second)
        mock = client.post(
            f'/api/v1/publication-revisions/{frozen["revision"]["id"]}/draft-operations',
            headers={"Idempotency-Key": "simulated-draft"},
            json={"expected_task_version": frozen["task"]["version"], "draft_slot": "primary",
                  "simulation_mode": "unknown"},
        )
        assert mock.is_success, mock.text
        with repo.connection:
            repo.connection.execute("UPDATE draft_operations SET status = ? WHERE id = ?",
                                    (status, mock.json()["operation"]["id"]))
        response = client.post("/api/v1/article-tasks/batch-delete", json={"task_ids": [first["id"], second["id"]]})
        assert response.status_code == 409
        for task in (first, second):
            assert client.get("/api/v1/article-tasks/" + task["id"]).status_code == 200
            assert cover(repo, task)[1].is_file()
        assert not pending(repo)
