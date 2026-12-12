from __future__ import annotations

import os
import sqlite3
import stat
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_data_recovery import frozen, make_dataset
from visual_director import backup_verification
from visual_director.backup_verification import is_redirected, iter_backup_entries, verify_data_backup
from visual_director.data_recovery import DATASET_DATABASE, _copy_dataset, inspect_dataset, recover_dataset
from visual_director.upgrade_data import BACKUP_INFO, backup_upgrade_data, capture_upgrade_data, dataset_snapshot


@pytest.fixture(autouse=True)
def isolated_runtime(monkeypatch, tmp_path):
    monkeypatch.setenv("VISUAL_DIRECTOR_DB", ":memory:")
    monkeypatch.setenv("VISUAL_DIRECTOR_ENV_FILE", str(tmp_path / "empty.env"))


def _contents(root: Path) -> dict:
    return {
        file.relative_to(root): (file.stat().st_mtime_ns, file.read_bytes())
        for file in root.rglob("*") if file.is_file()
    }


@pytest.mark.parametrize("with_sidecars", [False, True])
def test_wal_snapshot_is_read_only_with_or_without_empty_sidecars(tmp_path, with_sidecars):
    source = tmp_path / "data"
    make_dataset(source, ["one", "two"])
    with closing(sqlite3.connect(source / DATASET_DATABASE)) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
    if with_sidecars:
        result = backup_upgrade_data(capture_upgrade_data(tmp_path))
        root = Path(result["backup_root"])
        for suffix in ("-wal", "-shm"):
            (root / (DATASET_DATABASE + suffix)).touch()
    else:
        root = tmp_path / "独立备份#1"
        _copy_dataset(source, root)
        assert not list(root.glob("*.db-*"))
    before = _contents(root)
    assert verify_data_backup(root) == {"status": "verified", "task_count": 2, "reason": None}
    assert _contents(root) == before


def test_verification_never_ignores_live_wal_changes_or_affects_normal_inspection(tmp_path):
    make_dataset(tmp_path, ["one"])
    with closing(sqlite3.connect(tmp_path / DATASET_DATABASE)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("UPDATE tasks SET selected_plan_id = 'missing'")
        db.commit()
        assert not inspect_dataset(tmp_path).export_ready
        before = _contents(tmp_path)
        assert verify_data_backup(tmp_path)["status"] == "unavailable"
        assert _contents(tmp_path) == before


def test_changed_backup_is_not_verified(tmp_path, monkeypatch):
    make_dataset(tmp_path, ["one"])
    fingerprint = backup_verification._fingerprint

    def interrupted(*args, **kwargs):
        value = fingerprint(*args, **kwargs)
        (tmp_path / DATASET_DATABASE).unlink()
        return value

    monkeypatch.setattr(backup_verification, "_fingerprint", interrupted)
    assert verify_data_backup(tmp_path)["status"] == "unavailable"


def test_text_only_backup_is_recoverable_without_asset_directories(tmp_path):
    make_dataset(tmp_path, ["one"])
    copy = tmp_path / "文字稿"
    copy.mkdir()
    (copy / DATASET_DATABASE).write_bytes((tmp_path / DATASET_DATABASE).read_bytes())
    assert verify_data_backup(copy) == {"status": "verified", "task_count": 1, "reason": None}


def test_verified_upgrade_snapshot_can_restore_and_switch_back(tmp_path):
    target = tmp_path / "data"
    make_dataset(target, ["first"])
    source = Path(backup_upgrade_data(capture_upgrade_data(tmp_path))["backup_root"])
    assert verify_data_backup(source)["status"] == "verified"
    with closing(sqlite3.connect(target / DATASET_DATABASE)) as db, db:
        db.execute("INSERT INTO tasks (id, updated_at) VALUES ('second', '2026-12-13')")
    current = dataset_snapshot(target)
    previous = recover_dataset(source_root=source, target_root=target, backup_root=source.parent,
                               activate=True, confirmed=True)
    assert dataset_snapshot(target)["task_ids"] == ["first"]
    assert not (target / BACKUP_INFO).exists()
    rollback = Path(previous["backup_root"])
    assert verify_data_backup(rollback) == {"status": "verified", "task_count": 2, "reason": None}
    recover_dataset(source_root=rollback, target_root=target, backup_root=source.parent,
                    activate=True, confirmed=True)
    restored = dataset_snapshot(target)
    assert restored["records"] == current["records"]
    assert restored["assets"] == current["assets"]


def test_inventory_walk_includes_all_plain_files_and_directories(tmp_path):
    extra = tmp_path / "other" / "nested"
    extra.mkdir(parents=True)
    (extra / "file").write_bytes(b"123")
    (tmp_path / "backup-info.json").write_bytes(b"{}")
    entries = dict(iter_backup_entries(tmp_path))
    assert set(entries) == set(tmp_path.rglob("*"))
    assert sum(info.st_size for info in entries.values() if stat.S_ISREG(info.st_mode)) == 5


@pytest.mark.parametrize("damage", ["raw", "frozen", "manifest", "plan"])
def test_frozen_backup_requires_originals_selected_plan_and_export_files(frozen, tmp_path, damage):
    root = tmp_path / "copy"
    _copy_dataset(frozen[0], root)
    assert verify_data_backup(root) == {"status": "verified", "task_count": 1, "reason": None}
    if damage == "raw":
        next((root / "image-assets").glob("raw-*")).unlink()
    elif damage == "frozen":
        next((root / "publication-assets").glob("*/*")).write_bytes(b"changed")
    else:
        with closing(sqlite3.connect(root / DATASET_DATABASE)) as db, db:
            db.execute("DELETE FROM publication_assets" if damage == "manifest"
                       else "UPDATE tasks SET selected_plan_id='missing'")
    before = _contents(root)
    result = verify_data_backup(root)
    assert result["status"] == "incomplete" and result["task_count"] == 1
    assert result["reason"] and str(root) not in str(result)
    assert _contents(root) == before


@pytest.mark.parametrize("damage", ["missing", "placeholder", "other", "broken", "journal", "pending", "malformed"])
def test_unusable_databases_are_not_reported_as_recoverable(tmp_path, damage):
    path = tmp_path / DATASET_DATABASE
    if damage == "placeholder":
        path.touch()
    elif damage == "other":
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE unrelated(id TEXT)")
    elif damage == "broken":
        path.write_bytes(b"private")
    elif damage != "missing":
        make_dataset(tmp_path, ["private"])
        if damage == "journal":
            (tmp_path / (DATASET_DATABASE + "-journal")).write_bytes(b"private")
        elif damage == "pending":
            (tmp_path / ".pending-recovery").write_bytes(b"private")
        else:
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE tasks SET progress_json='private'")
    before = _contents(tmp_path)
    result = verify_data_backup(tmp_path)
    assert result["status"] == ("incomplete" if damage in {"missing", "placeholder", "malformed"} else "unavailable")
    assert result["task_count"] == (1 if damage == "malformed" else None)
    assert result["reason"]
    assert "private" not in str(result) and str(tmp_path) not in str(result)
    assert _contents(tmp_path) == before


@pytest.mark.parametrize("entry", [DATASET_DATABASE, "theme-packs/custom/note", "image-assets/unreferenced"])
def test_hardlinks_block_verification_before_sqlite_reads(tmp_path, monkeypatch, entry):
    root = tmp_path / "backup"
    make_dataset(root, ["one"])
    path = root / entry
    path.parent.mkdir(exist_ok=True, parents=True)
    path.touch()
    (tmp_path / "outside").hardlink_to(path)
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: pytest.fail("opened redirected backup"))
    with pytest.raises(OSError):
        list(iter_backup_entries(root))
    assert verify_data_backup(root)["status"] == "unavailable"


def test_redirected_folder_is_rejected_without_descending(tmp_path, monkeypatch):
    root = tmp_path / "backup"
    make_dataset(root, ["one"])
    target = tmp_path / "private"
    target.mkdir()
    link = root / "image-assets/redirect"
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: pytest.fail("opened redirected backup"))
    assert verify_data_backup(root)["status"] == "unavailable"
    assert not is_redirected(SimpleNamespace(st_mode=stat.S_IFDIR, st_nlink=3))
