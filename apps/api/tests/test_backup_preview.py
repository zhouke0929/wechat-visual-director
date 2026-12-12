"""Exercise cleanup advice against real, isolated upgrade snapshots. No deletion."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from test_backup_catalog import _bytes, _snapshot
from test_data_recovery import make_dataset
from visual_director import backup_catalog
from visual_director.backup_catalog import locate_backup, preview_backups
from visual_director.data_recovery import DATASET_DATABASE
from visual_director.upgrade_data import backup_upgrade_data, capture_upgrade_data
from visual_director.version import runtime_identity


@pytest.fixture
def history(tmp_path, monkeypatch):
    install, data = tmp_path / "program", tmp_path / "共享 #1/data"
    install.mkdir()
    monkeypatch.setenv("VISUAL_DIRECTOR_INSTALL_ROOT", str(install))
    make_dataset(data, ["private-a"])
    return runtime_identity(database_path=data / DATASET_DATABASE)


def _backup(history):
    baseline = capture_upgrade_data(Path(history["install_root"]), target_data_root=Path(history["data_root"]))
    return Path(backup_upgrade_data(baseline)["backup_root"])


def _assert_protected(report, count=2):
    assert len(report["items"]) == count
    assert all(item["duplicate_of"] is None for item in report["items"])
    assert report["duplicate_count"] == report["reclaimable_bytes"] == 0


def test_preview_retains_one_verified_copy_per_history_and_never_writes(history, tmp_path):
    # A deleted article only exists in the first snapshot; the current database
    # must not itself count as another backup of the remaining article.
    with closing(sqlite3.connect(history["database_path"])) as db, db:
        db.execute("INSERT INTO tasks (id, updated_at) VALUES ('private-old', '2026-12-01')")
    original = _backup(history)
    with closing(sqlite3.connect(history["database_path"])) as db, db:
        db.execute("DELETE FROM tasks WHERE id='private-old'")
    copies = [_backup(history) for _ in range(3)]
    sizes = {"data--" + folder.name: _bytes(folder) for folder in copies}
    before = _snapshot(tmp_path)
    report = preview_backups(history)
    assert report == preview_backups(history)
    assert _snapshot(tmp_path) == before
    assert not report["partial"]
    assert len(report["items"]) == report["verified_count"] == 4
    assert report["total_bytes"] == _bytes(original) + sum(sizes.values())
    items = {item["id"]: item for item in report["items"]}
    old = items["data--" + original.name]
    assert old["task_count"] == 2 and old["duplicate_of"] is None
    keeper, = [key for key in sizes if items[key]["duplicate_of"] is None]
    assert report["duplicate_count"] == 2
    assert all(items[key]["duplicate_of"] == keeper for key in sizes if key != keeper)
    assert report["reclaimable_bytes"] == sum(sizes.values()) - sizes[keeper]
    assert re.fullmatch(r"[a-f0-9]{64}", report["cleanup_token"])
    serialized = json.dumps({k: v for k, v in report.items() if k != "cleanup_token"}, ensure_ascii=False)
    assert all(marker not in serialized for marker in ('"path"', tmp_path.name, "private-", "原来正文"))
    assert not re.search(r"[a-f0-9]{64}", serialized)


@pytest.mark.parametrize("change", ["id", "markdown", "image", "publication", "theme"])
def test_equal_task_counts_and_sizes_do_not_prove_identical_history(history, change):
    data = Path(history["data_root"])
    theme = data / "theme-packs/custom/style.json"
    theme.parent.mkdir(parents=True)
    theme.write_bytes(b'{"v":1}')
    first = _backup(history)
    if change in ("id", "markdown"):
        with closing(sqlite3.connect(history["database_path"])) as db, db:
            if change == "id":
                db.execute("UPDATE tasks SET id='private-b'")
            else:
                db.execute("UPDATE tasks SET markdown='编辑正文'")
    elif change == "image":
        (data / "image-assets/image.png").write_bytes(b"newer")
    elif change == "publication":
        (data / "publication-assets/article.html").write_bytes(b"no")
    else:
        theme.write_bytes(b'{"v":2}')
    second = _backup(history)
    assert (first / DATASET_DATABASE).stat().st_size == (second / DATASET_DATABASE).stat().st_size
    report = preview_backups(history)
    assert report["verified_count"] == 2
    _assert_protected(report)


def test_identical_data_in_different_owners_is_not_redundant(history):
    shared = _backup(history)
    shutil.copytree(shared, Path(history["install_root"]) / "backups" / shared.name)
    report = preview_backups(history)
    assert report["verified_count"] == 2
    _assert_protected(report)


@pytest.mark.parametrize("name", ["image-assets/extra.png", "theme-packs/other/theme.json", "notes/other.txt"])
def test_preserve_extra_files_even_if_not_referenced_by_the_database(history, name):
    first = _backup(history)
    _backup(history)
    extra = first / name
    extra.parent.mkdir(parents=True, exist_ok=True)
    extra.write_bytes(b"private-extra")
    _assert_protected(preview_backups(history))


def test_even_identical_unmanaged_files_are_not_cleanup_targets(history):
    for _ in range(2):
        (_backup(history) / "personal-note.txt").write_bytes(b"private-owned-by-user")
    _assert_protected(preview_backups(history))


@pytest.mark.parametrize("extra", ["metadata", "sqlite_header", "empty_directory"])
def test_do_not_discard_changes_outside_sql_export(history, extra):
    first = _backup(history)
    _backup(history)
    if extra == "metadata":
        note = first / "backup-info.json"
        label = json.loads(note.read_text(encoding="utf-8"))
        note.write_text(json.dumps({**label, "memo": "private-note"}), encoding="utf-8")
    elif extra == "sqlite_header":
        with closing(sqlite3.connect(first / DATASET_DATABASE)) as db:
            db.execute("PRAGMA user_version = 123")
    else:
        (first / "theme-packs" / "custom").mkdir()
    report = preview_backups(history)
    assert report["verified_count"] == 2
    _assert_protected(report)


def test_first_copy_changes_during_check_of_second(history, monkeypatch):
    _backup(history)
    _backup(history)
    checked = []
    inspect = backup_catalog.inspect_backup

    def replace_previous(path, **kwargs):
        if checked:
            (checked[0] / DATASET_DATABASE).write_bytes(b"not a valid backup")
        checked.append(path)
        return inspect(path, **kwargs)

    monkeypatch.setattr(backup_catalog, "inspect_backup", replace_previous)
    report = preview_backups(history)
    assert report["partial"] and report["total_bytes"] is None
    assert report["verified_count"] == 1
    assert report["items"][0]["status"] == "unavailable"
    _assert_protected(report)


def test_keeper_moved_while_rechecking_other_copy(history, tmp_path, monkeypatch):
    _backup(history)
    _backup(history)
    first, second = backup_catalog.list_backups(history)["items"]
    current = backup_catalog.still_current

    def move_keeper(path, revision):
        if path == Path(second["path"]):
            Path(first["path"]).rename(tmp_path / "moved")
        return current(path, revision)

    monkeypatch.setattr(backup_catalog, "still_current", move_keeper)
    report = preview_backups(history)
    assert report["partial"] and report["total_bytes"] is None
    assert report["verified_count"] == 1
    assert report["items"][0]["status"] == "unavailable"
    _assert_protected(report)


def test_copy_finished_after_listing_does_not_use_stale_size(history, monkeypatch):
    _backup(history)
    copying = _backup(history)
    image = copying / "image-assets" / "image.png"
    contents = image.read_bytes()
    image.write_bytes(contents[:1])
    inspect = backup_catalog.inspect_backup

    def finish_copy(path, **kwargs):
        if path == copying:
            image.write_bytes(contents)
        return inspect(path, **kwargs)

    monkeypatch.setattr(backup_catalog, "inspect_backup", finish_copy)
    report = preview_backups(history)
    assert report["partial"] and report["total_bytes"] is None
    assert report["verified_count"] == 1
    _assert_protected(report)


def test_live_database_under_backup_root_is_never_a_candidate(history, monkeypatch):
    live = _backup(history)
    _backup(history)
    owner = live.parent.parent
    monkeypatch.setenv("VISUAL_DIRECTOR_INSTALL_ROOT", str(owner))
    identity = runtime_identity(database_path=live / DATASET_DATABASE)
    report = preview_backups(identity)
    assert report["partial"] and report["total_bytes"] is None
    _assert_protected(report, count=1)
    assert locate_backup(identity, "install--" + live.name) is None


def test_preview_rechecks_previously_identical_backups_after_loss(history, tmp_path):
    with closing(sqlite3.connect(history["database_path"])) as db, db:
        db.execute("CREATE TABLE image_candidates(output_filename TEXT, output_sha256 TEXT)")
        db.execute("INSERT INTO image_candidates VALUES ('image.png', ?)", (hashlib.sha256(b"image").hexdigest(),))
    _backup(history)
    damaged = _backup(history)
    assert preview_backups(history)["duplicate_count"] == 1
    (damaged / "image-assets/image.png").rename(tmp_path / "missing.png")
    report = preview_backups(history)
    _assert_protected(report)
    assert {item["status"] for item in report["items"]} == {"verified", "incomplete"}
    (damaged / DATASET_DATABASE).write_bytes(b"private-corrupt")
    report = preview_backups(history)
    _assert_protected(report)
    assert {item["status"] for item in report["items"]} == {"verified", "unavailable"}
