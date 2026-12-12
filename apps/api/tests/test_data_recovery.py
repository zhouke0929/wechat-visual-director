from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from visual_director import data_recovery
from visual_director.data_recovery import DATASET_DATABASE, DataRecoveryError, inspect_dataset, recover_dataset


def make_dataset(root: Path, task_ids: list[str]) -> None:
    """A legacy workbench with readable text and no newer editing columns yet."""
    root.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(root / "visual-director.db")
    connection.executescript("""
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY, updated_at TEXT NOT NULL, created_at TEXT DEFAULT '2026-08-01',
            account_id TEXT DEFAULT 'default', title TEXT DEFAULT '记录', article_type TEXT DEFAULT 'viewpoint_trend',
            status TEXT DEFAULT 'created', history_window INTEGER DEFAULT 5, version INTEGER DEFAULT 1,
            brand_profile_version TEXT DEFAULT 'example_0.1', fixed_footer_asset_version TEXT DEFAULT 'none',
            selected_plan_id TEXT, selection_change_count INTEGER DEFAULT 0,
            markdown TEXT DEFAULT '原来正文', source_hash TEXT DEFAULT 'old-source',
            input_summary_json TEXT DEFAULT '{}', progress_json TEXT DEFAULT '[]', last_error_json TEXT
        );
        CREATE TABLE plans (id TEXT PRIMARY KEY, task_id TEXT, plan_index INTEGER, plan_json TEXT,
                            artifact_id TEXT, created_at TEXT);
        CREATE TABLE artifacts (id TEXT PRIMARY KEY, task_id TEXT, plan_id TEXT, html TEXT, created_at TEXT);
    """)
    connection.executemany(
        "INSERT INTO tasks (id, updated_at) VALUES (?, ?)",
        [(task_id, f"2026-08-{index + 1:02d}T00:00:00+00:00") for index, task_id in enumerate(task_ids)],
    )
    connection.commit()
    connection.close()
    (root / "image-assets").mkdir()
    (root / "publication-assets").mkdir()
    (root / "image-assets" / "image.png").write_bytes(b"image")
    (root / "publication-assets" / "article.html").write_text("ok", encoding="utf-8")


def test_inspect_dataset_reports_database_and_assets(tmp_path: Path) -> None:
    root = tmp_path / "source"
    make_dataset(root, ["task-a", "task-b"])
    result = inspect_dataset(root)
    assert result.healthy is True
    assert result.task_count == 2
    assert result.image_asset_count == 1
    assert result.publication_asset_count == 1


def test_recover_into_empty_target(tmp_path: Path) -> None:
    source = tmp_path / "source"
    target = tmp_path / "target"
    make_dataset(source, ["task-a"])
    result = recover_dataset(source_root=source, target_root=target, backup_root=tmp_path / "backups")
    assert result["mode"] == "migrate"
    assert inspect_dataset(target).task_count == 1
    assert (target / "image-assets" / "image.png").is_file()


def test_recovery_reads_chinese_path_with_hash_as_literal(tmp_path: Path) -> None:
    source = tmp_path / "旧稿#2026"
    target = tmp_path / "归档#本地"
    make_dataset(source, ["task-a"])
    assert inspect_dataset(source).task_count == 1
    result = recover_dataset(source_root=source, target_root=target, backup_root=tmp_path / "backups")
    assert result["recovered"]["task_count"] == 1
    assert (target / "image-assets" / "image.png").read_bytes() == b"image"
    assert not (tmp_path / "旧稿").exists()
    assert not (tmp_path / "归档").exists()


def test_nonempty_target_requires_explicit_activation_and_keeps_backup(tmp_path: Path) -> None:
    source = tmp_path / "source"
    target = tmp_path / "target"
    make_dataset(source, ["old-task"])
    make_dataset(target, ["new-task"])
    with pytest.raises(DataRecoveryError) as error:
        recover_dataset(source_root=source, target_root=target, backup_root=tmp_path / "backups")
    assert error.value.code == "target_has_tasks"

    result = recover_dataset(
        source_root=source,
        target_root=target,
        backup_root=tmp_path / "backups",
        activate=True,
        confirmed=True,
    )
    assert result["mode"] == "activate"
    assert inspect_dataset(target).task_count == 1
    backup = Path(result["backup_root"])
    connection = sqlite3.connect(backup / "visual-director.db")
    try:
        assert connection.execute("SELECT id FROM tasks").fetchone()[0] == "new-task"
    finally:
        connection.close()


@pytest.mark.parametrize("with_database", [False, True])
def test_theme_only_target_requires_confirmation_and_keeps_theme_backup(tmp_path: Path, with_database: bool) -> None:
    source = tmp_path / "source"
    target = tmp_path / "target"
    backup_root = tmp_path / "backups"
    make_dataset(source, ["old-task"])
    if with_database:
        target.mkdir()
        connection = sqlite3.connect(target / "visual-director.db")
        connection.close()
    theme_file = target / "theme-packs" / "local-theme" / "manifest.json"
    theme_file.parent.mkdir(parents=True)
    theme_file.write_text("{}", encoding="utf-8")
    assert inspect_dataset(target).theme_pack_file_count == 1

    args = dict(source_root=source, target_root=target, backup_root=backup_root)
    with pytest.raises(DataRecoveryError) as error:
        recover_dataset(**args)
    assert error.value.code == "target_has_assets"
    with pytest.raises(DataRecoveryError) as error:
        recover_dataset(**args, activate=True)
    assert error.value.code == "confirmation_required"
    assert theme_file.is_file()

    result = recover_dataset(**args, activate=True, confirmed=True)
    assert result["mode"] == "activate"
    assert (Path(result["backup_root"]) / theme_file.relative_to(target)).read_text(encoding="utf-8") == "{}"


def _recover(tmp_path, source, target):
    return recover_dataset(source_root=source, target_root=target, backup_root=tmp_path / "backups",
                           activate=True, confirmed=True)


def _files(root):
    return {file.relative_to(root).as_posix(): hashlib.sha256(file.read_bytes()).hexdigest()
            for file in root.rglob("*") if file.is_file() and not file.name.startswith(".")}


@pytest.mark.parametrize("schema", ["CREATE TABLE notes(id TEXT)", "CREATE TABLE tasks(id TEXT, updated_at TEXT)"])
def test_sqlite_is_not_necessarily_article_data(tmp_path, schema):
    source, target = tmp_path / "other", tmp_path / "working"
    source.mkdir()
    with closing(sqlite3.connect(source / DATASET_DATABASE)) as db:
        db.execute(schema)
    make_dataset(target, ["keep"])
    original = _files(target)
    with pytest.raises(DataRecoveryError):
        _recover(tmp_path, source, target)
    assert _files(target) == original
    result = inspect_dataset(source)
    assert result.sqlite_ok and not result.is_product and not result.articles_readable and not result.export_ready
    assert not result.healthy


def test_no_images_needed_for_plain_text_and_invalid_edit_data_blocks_recovery(tmp_path):
    source = tmp_path / "source"
    make_dataset(source, ["plain"])
    for directory in ("image-assets", "publication-assets"):
        shutil.rmtree(source / directory)
    result = _recover(tmp_path, source, tmp_path / "target")["recovered"]
    assert result["articles_readable"] and result["export_ready"] and not result["asset_issues"]
    with closing(sqlite3.connect(source / DATASET_DATABASE)) as db, db:
        db.execute("ALTER TABLE tasks ADD COLUMN content_edits_json TEXT DEFAULT 'broken'")
    result = inspect_dataset(source)
    assert result.sqlite_ok and result.is_product and not result.articles_readable and not result.export_ready
    with pytest.raises(DataRecoveryError):
        _recover(tmp_path, source, tmp_path / "target")


@pytest.fixture
def frozen(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from test_api_workflow import _freeze_publication, _png_bytes, _prepare_publication_ready_task
    from visual_director.image_provider import MockImageProvider
    from visual_director.main import create_app

    source = tmp_path / "frozen"
    monkeypatch.setenv("VISUAL_DIRECTOR_ENV_FILE", str(tmp_path / "test.env"))
    app = create_app(str(source / DATASET_DATABASE), image_provider=MockImageProvider())
    repo = app.state.repository
    with closing(repo.connection), TestClient(app) as client:
        task, plan = _prepare_publication_ready_task(client)
        endpoint = f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}'
        slot = client.get(endpoint + "/image-slots").json()["items"][0]
        width = 720 if slot["aspect_ratio"] == "4:3" else 960
        adopted = client.post(f'{endpoint}/image-slots/{slot["image_slot_id"]}/replace',
                              data={"expected_image_revision": slot["state"]["image_revision"]},
                              files={"image_file": ("photo.png", _png_bytes(width, 540), "image/png")})
        assert adopted.status_code == 200, adopted.text
        image, = adopted.json()["image_slot"]["candidates"]
        revision = _freeze_publication(client, task)["revision"]
        assets = repo.list_publication_assets(revision["id"])
        urls = {a["content_url"]: a["output_sha256"] for a in assets}
        urls.update({a["content_url"]: a["output_sha256"] for a in repo.list_preflight_asset_replacements(task["id"])})
        urls[image["content_url"]] = image["output_sha256"]
        urls[image["raw_content_url"]] = image["raw_output_sha256"]
    return source, revision, urls


@pytest.mark.parametrize("damage", ["db_only", "replaced", "manifest_row", "candidate_row", "raw"])
def test_incomplete_assets_listed_without_touching_good_target(tmp_path, frozen, damage):
    source, _, _ = frozen
    target = tmp_path / "working"
    make_dataset(target, ["keep"])
    original = _files(target)
    if damage == "db_only":
        source = tmp_path / "database-only"
        source.mkdir()
        shutil.copy2(frozen[0] / DATASET_DATABASE, source / DATASET_DATABASE)
    elif damage == "replaced":
        next((source / "publication-assets").glob("*/*")).write_bytes(b"wrong image")
    elif damage == "raw":
        next((source / "image-assets").glob("raw-*")).unlink()
    else:
        with closing(sqlite3.connect(source / DATASET_DATABASE)) as db, db:
            if damage == "candidate_row":
                db.execute("DELETE FROM image_candidates")
            else:
                db.execute("DELETE FROM publication_assets WHERE asset_role = 'cover'")
    with pytest.raises(DataRecoveryError) as error:
        _recover(tmp_path, source, target)
    assert _files(target) == original
    result = inspect_dataset(source)
    assert result.sqlite_ok and result.is_product and result.articles_readable and not result.export_ready
    assert not result.healthy
    issues = error.value.details["source"]["asset_issues"]
    assert issues and all("path" in item and "reason" in item for item in issues)
    if damage == "db_only":
        assert {"publication-assets", "image-assets"} <= {item["path"].split("/")[0] for item in issues}
    else:
        reason = {"replaced": "hash_mismatch", "raw": "missing_file"}.get(damage, "missing_record")
        assert any(item["reason"] == reason for item in issues)


def test_restored_frozen_assets_are_retrievable_without_original(tmp_path, frozen):
    from fastapi.testclient import TestClient
    from visual_director.main import create_app

    source, revision, urls = frozen
    target = tmp_path / "target"
    result = _recover(tmp_path, source, target)
    assert result["recovered"]["export_ready"]
    source.rename(tmp_path / "disconnected")
    app = create_app(str(target / DATASET_DATABASE))
    with closing(app.state.repository.connection), TestClient(app) as client:
        assert client.get(revision["preview_url"]).status_code == 200
        assert revision["asset_summary"]["planned_image_count"] == revision["asset_summary"]["cover_count"] == 1
        assert len(urls) >= 5
        for url, digest in urls.items():
            response = client.get(url)
            assert response.status_code == 200
            assert hashlib.sha256(response.content).hexdigest() == digest


@pytest.mark.parametrize(("fail_at", "crash"), [(2, False), (2, True), (3, True), (5, True), (7, True)])
def test_move_failure_rolls_back_before_restart(tmp_path, monkeypatch, fail_at, crash):
    from visual_director.repository import Repository

    home = tmp_path / "shared"
    source, target = tmp_path / "source", home / "data"
    make_dataset(source, ["new"])
    make_dataset(target, ["old"])
    (target / "image-assets" / "image.png").write_bytes(b"old image")
    (target / "theme-packs").mkdir()
    (target / "theme-packs" / "theme.json").write_bytes(b"old theme")
    original = _files(target)
    move = data_recovery._move
    calls = 0

    def interrupted(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == fail_at:
            if crash:
                raise SystemExit("abrupt shutdown")
            raise OSError("injected move failure")
        return move(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(data_recovery, "_move", interrupted)
        with pytest.raises(SystemExit if crash else DataRecoveryError):
            _recover(tmp_path, source, target)
    assert calls >= fail_at
    assert (target / DATASET_DATABASE).is_file()
    if crash:
        interrupted_files = _files(target)
        scan = inspect_dataset(target)
        assert not scan.healthy and not scan.export_ready and "重新启动" in scan.error
        assert _files(target) == interrupted_files
    if not crash:
        assert _files(target) == original
    elif fail_at == 3 and os.name == "nt":
        # The actual launcher checks the registered DB before Python starts, even
        # if interruption occurred when the image directory was not yet installed.
        from test_windows_install_paths import lit, run_ps

        assert not (target / "image-assets").exists()
        (home / "profile.json").write_text(json.dumps({
            "schema_version": "user_profile.v1", "profile_id": "demo", "data_root": str(target),
            "runtime_root": str(home / "runtime"), "config_file": str(home / "config/.env.local"),
        }), encoding="utf-8")
        process, profile = run_ps(tmp_path, f"Read-WvdUserProfile {lit(home)} | ConvertTo-Json")
        assert process.returncode == 0 and profile["profile_id"] == "demo"
    db = Repository(str(target / DATASET_DATABASE))
    with closing(db.connection):
        assert db.get_task("old")["id"] == "old"
        assert (target / "image-assets/image.png").read_bytes() == b"old image"
        assert (target / "theme-packs/theme.json").read_bytes() == b"old theme"
    backup, = (tmp_path / "backups").glob("data-before-recovery-*")
    assert inspect_dataset(backup).export_ready
    assert (backup / "image-assets/image.png").read_bytes() == b"old image"
    assert _recover(tmp_path, source, target)["recovered"]["export_ready"]


@pytest.mark.parametrize("busy", ["source", "target"])
def test_running_workbench_prevents_recovery(tmp_path, busy):
    from visual_director.repository import Repository

    source, target = tmp_path / "source", tmp_path / "target"
    make_dataset(source, ["new"])
    make_dataset(target, ["old"])
    db = Repository(str((source if busy == "source" else target) / DATASET_DATABASE))
    with closing(db.connection), pytest.raises(DataRecoveryError) as error:
        _recover(tmp_path, source, target)
    assert error.value.code == "dataset_busy"
    assert _recover(tmp_path, source, target)["recovered"]["export_ready"]


@pytest.mark.parametrize("damage", ["backup", "stage", "installed"])
def test_copy_integrity_failure_retains_all_old_files(tmp_path, monkeypatch, damage):
    source, target = tmp_path / "source", tmp_path / "target"
    make_dataset(source, ["new"])
    make_dataset(target, ["old"])
    before = _files(target)
    copy = data_recovery._copy_dataset
    move = data_recovery._move

    def change_copy(root, destination):
        copy(root, destination)
        if damage == ("backup" if root == target else "stage"):
            (destination / "image-assets/image.png").write_bytes(b"different")

    def change_installed(origin, destination):
        move(origin, destination)
        if damage == "installed" and origin.parent.name == "new" and destination == target / "image-assets":
            (destination / "image.png").write_bytes(b"different")

    monkeypatch.setattr(data_recovery, "_copy_dataset", change_copy)
    monkeypatch.setattr(data_recovery, "_move", change_installed)
    with pytest.raises(DataRecoveryError) as error:
        _recover(tmp_path, source, target)
    assert error.value.code == {"backup": "backup_verification_failed", "stage": "staging_verification_failed",
                                "installed": "recovery_verification_failed"}[damage]
    assert _files(target) == before


def test_sqlite_writer_prevents_activation(tmp_path):
    source, target = tmp_path / "source", tmp_path / "target"
    make_dataset(source, ["new"])
    make_dataset(target, ["old"])
    with closing(sqlite3.connect(target / DATASET_DATABASE)) as writer:
        writer.execute("UPDATE tasks SET markdown = '未提交的修改'")
        with pytest.raises(DataRecoveryError) as error:
            _recover(tmp_path, source, target)
        assert error.value.code == "dataset_busy"
        writer.commit()
        assert writer.execute("SELECT markdown FROM tasks").fetchone()[0] == "未提交的修改"


def test_existing_file_with_a_managed_directory_name_is_never_removed(tmp_path):
    source, target = tmp_path / "source", tmp_path / "target"
    make_dataset(source, ["new"])
    target.mkdir()
    conflict = target / "theme-packs"
    conflict.write_bytes(b"keep")
    with pytest.raises(DataRecoveryError) as error:
        _recover(tmp_path, source, target)
    assert error.value.code == "unsafe_dataset_path"
    assert conflict.read_bytes() == b"keep"
