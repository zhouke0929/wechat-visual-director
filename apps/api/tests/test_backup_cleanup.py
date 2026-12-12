"""All mutations are restricted to isolated pytest profiles, never the user's data."""
from __future__ import annotations

import shutil
from contextlib import contextmanager
from pathlib import Path

import pytest

from test_backup_catalog import _bytes, _link_directory, _snapshot
from test_backup_preview import _backup, history  # noqa: F401 - isolated profile fixture
from visual_director import backup_cleanup
from visual_director.backup_catalog import preview_backups
from visual_director.backup_cleanup import BackupCleanupError, cleanup_backups
from visual_director.data_recovery import DATASET_DATABASE


def _pair(history):
    first, second = _backup(history), _backup(history)
    report = preview_backups(history)
    assert report["duplicate_count"] == 1 and report["cleanup_token"]
    keep, drop = [first.parent / item["id"].split("--", 1)[1] for item in report["items"]]
    assert {keep, drop} == {first, second}
    return keep, drop, report["cleanup_token"]


def _clean(history, token):
    return cleanup_backups(history, preview_token=token, confirm=True)


def _cannot_clean(history, token):
    with pytest.raises(BackupCleanupError) as error:
        _clean(history, token)
    assert error.value.code == "backup_cleanup_stale"


def test_article_bytes_count_only_owned_files(history):
    root = Path(history["data_root"])
    expected = _bytes(root)
    (root / "private-note").write_bytes(b"private")
    (root / "publication-assets" / "other").write_bytes(b"html")
    assert preview_backups(history)["article_bytes"] == expected + 4
    assert preview_backups(history)["cleanup_token"] is None


@pytest.mark.parametrize("confirm", [False, None, "true", 1])
def test_preview_is_not_consent(history, tmp_path, confirm):
    _, _, token = _pair(history)
    before = _snapshot(tmp_path)
    with pytest.raises(BackupCleanupError, match="确认"):
        cleanup_backups(history, preview_token=token, confirm=confirm)
    assert _snapshot(tmp_path) == before


def test_clean_only_duplicates_and_never_live_data_or_related_files(history, tmp_path):
    keeper, drop, _ = _pair(history)
    root = Path(history["data_root"])
    (root / "image-assets/image.png").write_bytes(b"different")
    unique = _backup(history)
    foreign = tmp_path / "other" / "backups" / drop.name
    shutil.copytree(drop, foreign)
    host = keeper.parent / "host-skills"
    host.mkdir()
    (host / "extra").write_bytes(b"host")
    protected = [keeper, root, unique, foreign, host]
    before = [_snapshot(path) for path in protected]
    preview = preview_backups(history)
    size = _bytes(drop)
    result = _clean(history, preview["cleanup_token"])
    assert result["status"] == "complete"
    assert result["removed_count"] == 1 and result["remaining_count"] == 0
    assert result["removed_bytes"] == preview["reclaimable_bytes"] == size
    assert not drop.exists()
    assert [_snapshot(path) for path in protected] == before
    assert not list(keeper.parent.glob(".backup-cleaning-*"))
    _cannot_clean(history, preview["cleanup_token"])


@pytest.mark.parametrize("change", [
    "missing_keeper", "corrupt_keeper", "new_copy", "target_replaced", "both_changed",
    "link", "missing_db", "pending_recovery", "unfinished_cleanup", "identity",
])
def test_recheck_binds_both_copies_and_cannot_expand_scope(history, tmp_path, change):
    keep, drop, token = _pair(history)
    if change == "missing_keeper":
        keep.rename(tmp_path / "removed")
    elif change == "corrupt_keeper":
        (keep / DATASET_DATABASE).write_bytes(b"not SQLite")
    elif change == "new_copy":
        _backup(history)
    elif change == "target_replaced":
        drop.rename(tmp_path / "moved")
        shutil.copytree(tmp_path / "moved", drop)
    elif change == "both_changed":
        for path in (keep, drop):
            (path / "image-assets/image.png").write_bytes(b"newer")
    elif change == "link":
        outside = tmp_path / "outside"
        drop.rename(outside)
        _link_directory(drop, outside)
    elif change == "missing_db":
        Path(history["database_path"]).rename(tmp_path / "moved-db")
    elif change == "pending_recovery":
        (Path(history["data_root"]) / ".pending-recovery").touch()
    elif change == "unfinished_cleanup":
        (keep.parent / ".backup-cleaning-interrupted").mkdir()
    else:
        history["fingerprint"] = "other-install"
    before = _snapshot(tmp_path)
    _cannot_clean(history, token)
    assert _snapshot(tmp_path) == before


def test_cli_and_workbench_cannot_both_claim_same_directory(history):
    keep, drop, token = _pair(history)
    with backup_cleanup._owner_lock(keep.parent):
        with pytest.raises(BackupCleanupError) as error:
            _clean(history, token)
        assert error.value.code == "backup_cleanup_busy"
    assert keep.exists() and drop.exists()
    assert _clean(history, preview_backups(history)["cleanup_token"])["removed_count"] == 1


def test_other_group_changes_while_acquiring_lock_stops_entire_batch(history, monkeypatch):
    keep, drop, _ = _pair(history)
    (Path(history["data_root"]) / "image-assets/image.png").write_bytes(b"another")
    other, duplicate = _backup(history), _backup(history)
    preview = preview_backups(history)
    assert preview["duplicate_count"] == 2
    acquire = backup_cleanup._owner_lock

    @contextmanager
    def change_after_scanning(root):
        with acquire(root):
            (keep / "image-assets/image.png").write_bytes(b"newer")
            yield

    monkeypatch.setattr(backup_cleanup, "_owner_lock", change_after_scanning)
    _cannot_clean(history, preview["cleanup_token"])
    assert all((p / DATASET_DATABASE).is_file() for p in [keep, drop, other, duplicate])


@pytest.mark.parametrize("change", ["keeper", "new_file", "new_folder_at_original_name"])
def test_change_after_claim_stops_before_unlink(history, monkeypatch, change):
    keep, drop, token = _pair(history)
    before = _snapshot(drop)
    rename = Path.rename

    def after_rename(path, dest):
        result = rename(path, dest)
        if path == drop:
            if change == "keeper":
                (keep / DATASET_DATABASE).write_bytes(b"lost")
            else:
                (dest / "unconfirmed").write_bytes(b"new")
                if change == "new_folder_at_original_name":
                    path.mkdir()
                    (path / "other").write_bytes(b"preserve")
        return result

    monkeypatch.setattr(Path, "rename", after_rename)
    _cannot_clean(history, token)
    if change == "new_folder_at_original_name":
        assert (drop / "other").read_bytes() == b"preserve"
        pending, = keep.parent.glob(".backup-cleaning-*")
        drop = pending / drop.name
        report = preview_backups(history)
        assert report["partial"] and report["cleanup_token"] is None
    assert before.items() <= _snapshot(drop).items()
    if change != "keeper":
        assert (drop / "unconfirmed").read_bytes() == b"new"


def test_failed_file_deletion_reports_only_bytes_actually_removed(history, monkeypatch):
    keep, drop, token = _pair(history)
    retained, size = _snapshot(keep), _bytes(drop)
    unlink = Path.unlink
    removed = []

    def fail_on_second_file(path, **kwargs):
        if drop.name in path.parts:
            if removed:
                raise PermissionError
            removed.append(path.stat().st_size)
        return unlink(path, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_on_second_file)
    result = _clean(history, token)
    assert result["status"] == "partial" and result["removed_count"] == 0 and result["remaining_count"] == 1
    assert result["removed_bytes"] == removed[0] == size - _bytes(drop) > 0
    assert _snapshot(keep) == retained and not list(keep.parent.glob(".backup-cleaning-*"))
    _cannot_clean(history, token)
