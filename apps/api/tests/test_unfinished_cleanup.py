"""Cleanup can remove known, idle imports only, under the same write lock as a first plan."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path

import pytest

from host_fixture import submit_fixture
from test_backup_catalog import isolated_app, workbench  # noqa: F401
from test_source_import_workflow import animated_gif
from visual_director import repository
from visual_director.unfinished_cleanup import UnfinishedCleanupError


TASKS = "/api/v1/article-tasks"


def note(client, title="待核对", *, key=None, hours=25, cover=False):
    then = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    with pytest.MonkeyPatch.context() as p:
        p.setattr(repository, "utc_now", lambda: then)
        created = client.post(TASKS, files={
            "markdown_file": ("note.md", f"# {title}\n\n不应返回的正文。".encode(), "text/markdown"),
        }, headers={"Idempotency-Key": key} if key else {})
        assert created.status_code == 201, created.text
        task = created.json()["task"]
        if cover:
            from test_api_workflow import _png_bytes
            client.post(
                f'{TASKS}/{task["id"]}/preflight/findings/missing_cover/replace-asset',
                data={"expected_task_version": task["version"]},
                files={"image_file": ("note.png", _png_bytes(), "image/png")},
            ).raise_for_status()
        return task["id"]


def cleanup(repo, preview, *ids):
    return repo.cleanup_unfinished(preview_token=preview["cleanup_token"], task_ids=list(ids), confirm=True)


def test_only_idle_imports_in_preview_no_content_and_no_writes(tmp_path, workbench):
    with workbench(tmp_path) as client:
        repo = client.app.state.repository
        db = repo.connection
        old = note(client, "独立的样稿")
        note(client, "刚刚导入", hours=23.99)
        ready = note(client, "已交付")
        submit_fixture(client, f"{TASKS}/{ready}", 1).raise_for_status()
        with db:
            db.execute("UPDATE tasks SET status='created', selected_plan_id=NULL WHERE id=?", (ready,))
        before = db.total_changes
        preview = repo.preview_unfinished()
        assert db.total_changes == before
        assert preview == repo.preview_unfinished()
        assert preview["total_count"] == 2 and preview["protected_count"] == 1
        assert preview["total_bytes"] == sum(len(repo.get_task(i)["markdown"].encode())
                                             for i in [r["id"] for r in repo.list_tasks(include_unplanned=True)]
                                             if i != ready)
        assert [i["task_id"] for i in preview["items"]] == [old]
        assert [i["id"] for i in repo.list_tasks()] == [ready]
        assert all(s not in json.dumps(preview, ensure_ascii=False) for s in ["不应返回", "刚刚导入", "已交付"])
        assert client.post(TASKS + "/batch-delete", json={"task_ids": [old, ready]}).status_code == 409
        assert db.execute("SELECT count(*) FROM tasks").fetchone()[0] == 3


@pytest.mark.parametrize("column,value", [
    ("status", "analyzing"), ("status", "failed"), ("status", "unknown"), ("status", "publication_frozen"),
    ("updated_at", "2024-11-10"), ("created_at", "unknown"), ("selected_plan_id", "dangling"),
    ("progress_json", "[]"), ("progress_json", "{"), ("content_edits_json", '{"revision":2}'),
    ("active_publication_revision_id", "frozen"), ("last_error_json", "unknown"),
    ("publication_draft_metadata_json", '{"author":"已编辑"}'),
    ("source_hash", "broken"), ("normalized_markdown", "已变化"), ("markdown", ""), ("version", -1),
    ("input_summary_json", '{"preflight_report":{"status":"UNKNOWN"}}'),
])
def test_ambiguous_tasks_drop_out_and_void_confirmation(tmp_path, workbench, column, value):
    with workbench(tmp_path) as client:
        repo = client.app.state.repository
        first, second = note(client), note(client)
        preview = repo.preview_unfinished()
        with repo.connection as db:
            db.execute(f"UPDATE tasks SET {column}=? WHERE id=?", (value, second))
        with pytest.raises(UnfinishedCleanupError, match="清单已变化"):
            cleanup(repo, preview, first, second)
        assert [i["task_id"] for i in repo.preview_unfinished()["items"]] == [first]
        assert db.execute("SELECT count(*) FROM tasks").fetchone()[0] == 2


def test_first_plan_replay_context_and_legacy_records_prevent_deletion(tmp_path, workbench):
    with workbench(tmp_path) as client:
        repo = client.app.state.repository
        replayed = note(client, key="reuse-import")
        context, ready, edited, legacy = (note(client) for _ in range(4))
        preview = repo.preview_unfinished()
        assert len(preview["items"]) == 5
        assert note(client, hours=0, key="reuse-import") == replayed
        before = repo.get_task(context)
        client.get(f"{TASKS}/{context}/editorial-brief/context").raise_for_status()
        assert repo.get_task(context) == before
        submit_fixture(client, f"{TASKS}/{ready}", 1).raise_for_status()
        with repo.connection as db:
            db.execute("INSERT INTO audit_events VALUES ('unexpected', ?, 'unknown', '{}', ?)",
                       (edited, before["created_at"]))
            db.execute("INSERT INTO artifacts VALUES ('orphan', ?, 'dangling', '', ?)", (legacy, before["created_at"]))
        with pytest.raises(UnfinishedCleanupError):
            cleanup(repo, preview, context, ready)
        assert repo.preview_unfinished()["protected_count"] == 4
        assert not repo.preview_unfinished()["items"]
    with workbench(tmp_path) as client:
        assert client.app.state.repository.preview_unfinished()["protected_count"] == 4


def image(repo, task_id):
    row = repo.connection.execute("SELECT output_filename FROM preflight_asset_replacements WHERE task_id=?",
                                  (task_id,)).fetchone()
    return repo.image_asset_dir / row[0]


def test_unfinished_gif_import_counted_and_removed_on_confirmation(tmp_path, workbench):
    with workbench(tmp_path) as client:
        repo = client.app.state.repository
        markdown = b"# Sample\n\n![animation](clip.gif)"
        gif = animated_gif()
        then = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
        with pytest.MonkeyPatch.context() as p:
            p.setattr(repository, "utc_now", lambda: then)
            task = client.post(TASKS, files={"markdown_file": ("note.md", markdown, "text/markdown")}).json()["task"]
            client.post(
                f'{TASKS}/{task["id"]}/preflight/findings/source_image_requires_import/replace-asset',
                data={"expected_task_version": task["version"], "block_id": "block-002"},
                files={"image_file": ("clip.gif", gif, "image/gif")},
            ).raise_for_status()
        imported = image(repo, task["id"])
        assert imported.suffix == ".gif" and imported.read_bytes() == gif
        preview = repo.preview_unfinished()
        assert preview["total_bytes"] == len(markdown) + len(gif)
        assert cleanup(repo, preview, task["id"])["removed_count"] == 1
        assert not imported.exists()


def test_shared_file_is_counted_once_and_survives_cross_task_reuse(tmp_path, workbench):
    with workbench(tmp_path) as client:
        repo = client.app.state.repository
        first, kept = note(client, cover=True), note(client, cover=True)
        shared = image(repo, first)
        with repo.connection as db:
            db.execute("UPDATE preflight_asset_replacements SET output_filename=? WHERE task_id=?", (shared.name, kept))
        preview = repo.preview_unfinished()
        assert len(preview["items"]) == 2
        assert sum(item["size_bytes"] for item in preview["items"]) == preview["total_bytes"] + shared.stat().st_size
        result = cleanup(repo, preview, first)
        assert result["removed_count"] == 1 and result["status"] == "completed"
        assert shared.is_file() and image(repo, kept) == shared
        assert not db.execute("SELECT * FROM pending_asset_cleanup").fetchall()
        with pytest.raises(UnfinishedCleanupError):
            cleanup(repo, preview, kept)
        assert cleanup(repo, repo.preview_unfinished(), kept)["removed_count"] == 1
        assert not shared.exists()


def test_changed_file_or_text_and_unselected_new_import_invalidate_preview(tmp_path, workbench):
    with workbench(tmp_path) as client:
        repo = client.app.state.repository
        first = note(client, cover=True)
        snapshot = repo.preview_unfinished()
        # Same byte count, different contents.
        path = image(repo, first)
        data = bytes(path.stat().st_size)
        path.write_bytes(data)
        with pytest.raises(UnfinishedCleanupError):
            cleanup(repo, snapshot, first)
        assert path.read_bytes() == data
        assert repo.preview_unfinished()["total_bytes"] is None
        second = note(client)
        snapshot = repo.preview_unfinished()
        third = note(client, hours=0)
        with pytest.raises(UnfinishedCleanupError):
            cleanup(repo, snapshot, second, third)
        with repo.connection as db:
            db.execute("UPDATE tasks SET markdown='不同原稿' WHERE id=?", (second,))
        with pytest.raises(UnfinishedCleanupError):
            cleanup(repo, snapshot, second)
        assert len(repo.list_tasks(include_unplanned=True)) == 3


def test_protected_owner_replacing_shared_image_invalidates_previous_preview(tmp_path, workbench):
    with workbench(tmp_path) as client:
        repo = client.app.state.repository
        first, kept = note(client, cover=True), note(client, hours=0, cover=True)
        shared, previous = image(repo, first), image(repo, kept)
        with repo.connection as db:
            db.execute("UPDATE preflight_asset_replacements SET output_filename=? WHERE task_id=?", (shared.name, kept))
        preview = repo.preview_unfinished()
        assert len(preview["items"]) == 1
        with db:
            db.execute("UPDATE preflight_asset_replacements SET output_filename=? WHERE task_id=?", (previous.name, kept))
        with pytest.raises(UnfinishedCleanupError):
            cleanup(repo, preview, first)
        assert shared.is_file() and previous.is_file()
        assert db.execute("SELECT count(*) FROM tasks").fetchone()[0] == 2


def test_parallel_confirmations_only_one_can_succeed_and_unrelated_queue_is_untouched(tmp_path, workbench):
    with workbench(tmp_path) as client:
        repo = client.app.state.repository
        chosen = note(client, cover=True, key="chosen")
        image_path = image(repo, chosen)
        queued = repo.image_asset_dir / "unrelated.png"
        queued.write_bytes(b"other")
        with repo.connection as db:
            db.execute("INSERT INTO pending_asset_cleanup VALUES ('', ?, ?)",
                       (queued.name, hashlib.sha256(queued.read_bytes()).hexdigest()))
        other = repository.Repository(repo.database_path)
        try:
            previews = [repo.preview_unfinished(), other.preview_unfinished()]
            with pytest.raises(UnfinishedCleanupError):
                cleanup(other, previews[0], chosen)
            with ThreadPoolExecutor(max_workers=2) as pool:
                attempts = [pool.submit(cleanup, owner, snapshot, chosen)
                            for owner, snapshot in zip((repo, other), previews)]
            assert sorted(f.result()["removed_count"] if f.exception() is None else 0 for f in attempts) == [0, 1]
            assert any(isinstance(f.exception(), UnfinishedCleanupError) for f in attempts)
        finally:
            other.connection.close()
        assert queued.exists() and not image_path.exists()
        assert db.execute("SELECT filename FROM pending_asset_cleanup").fetchone()[0] == queued.name
        assert note(client, key="chosen") != chosen


def test_locked_file_is_rechecked_on_restart_and_rollback_leaves_no_job(tmp_path, workbench, monkeypatch):
    with workbench(tmp_path) as client:
        repo = client.app.state.repository
        selected = note(client, cover=True)
        path = image(repo, selected)
        preview = repo.preview_unfinished()
        with repo.connection as db:
            db.execute("CREATE TEMP TRIGGER refuse BEFORE DELETE ON tasks BEGIN SELECT RAISE(ABORT,'stop'); END")
        with pytest.raises(UnfinishedCleanupError, match="本次未清理"):
            cleanup(repo, preview, selected)
        assert image(repo, selected).exists()
        assert not db.execute("SELECT * FROM pending_asset_cleanup").fetchall()
        db.execute("DROP TRIGGER refuse")
        original = Path.unlink

        def busy(target, *args, **kwargs):
            if target == path:
                raise PermissionError("busy")
            return original(target, *args, **kwargs)

        with monkeypatch.context() as held:
            held.setattr(Path, "unlink", busy)
            result = cleanup(repo, repo.preview_unfinished(), selected)
        assert result["status"] == "partial" and result["removed_count"] == result["pending_asset_count"] == 1
        assert path.is_file()
        assert repo.preview_unfinished()["total_count"] == 0
    with workbench(tmp_path) as client:
        assert not path.exists()
        assert not client.app.state.repository.connection.execute("SELECT * FROM pending_asset_cleanup").fetchall()
