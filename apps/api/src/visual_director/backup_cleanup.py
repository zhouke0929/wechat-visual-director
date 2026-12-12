"""Delete only redundant snapshots from an explicitly confirmed, revalidated preview."""
from __future__ import annotations

import hmac
import os
import re
import stat
import tempfile
from contextlib import ExitStack, contextmanager
from pathlib import Path

from .backup_catalog import BackupPlan, _backup_path, _directory, list_backups, plan_backups
from .backup_verification import (
    BackupInspection, _check_snapshot, _revision, entry_revision, is_redirected, still_current,
)
from .data_recovery import DataRecoveryError


class BackupCleanupError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def _stale() -> BackupCleanupError:
    return BackupCleanupError("backup_cleanup_stale", "备份或占用信息有变化，请重新统计后再确认。")


def _plain_folder(path: Path) -> None:
    _directory(path)
    if path.resolve(strict=True) != path:
        raise _stale()


@contextmanager
def _owner_lock(root: Path):
    """Serialize CLI and workbench operations, including across installations."""
    try:
        _plain_folder(root)
        lock = root / ".backup-cleanup.lock"
        if os.path.lexists(lock):
            info = lock.lstat()
            if is_redirected(info) or not stat.S_ISREG(info.st_mode):
                raise _stale()
        handle = lock.open("a+b")
    except OSError as exc:
        raise _stale() from exc
    # The empty file persists so that waiters always refer to the same inode.
    # Closing the handle also releases ownership after an interrupted process.
    with handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise BackupCleanupError("backup_cleanup_busy", "备份正在处理中，请稍后重新统计。") from exc
        yield


def _validated_path(identity: dict, key: str, expected: BackupInspection) -> Path:
    path = _backup_path(identity, key)
    if not path or not expected.revision or not still_current(path, expected.revision):
        raise _stale()
    _plain_folder(path)
    return path


def _recheck_scope(identity: dict, plan: BackupPlan) -> None:
    # Between the full scan and acquiring the locks a second client may
    # have finished, or changed a keeper later in the deletion order.
    fresh = list_backups(identity, include_host_skills=False)
    original = plan.report["items"]
    if fresh["partial"] or len(fresh["items"]) != len(original):
        raise _stale()
    for now, then in zip(fresh["items"], original):
        if any(now[key] != then[key] for key in ("id", "timestamp", "time_kind", "source_version", "size_bytes")):
            raise _stale()
        key = now["id"]
        if key in plan.checks:
            _validated_path(identity, key, plan.checks[key])


def _remove_copy(path: Path, expected: BackupInspection, keeper: Path, retained: BackupInspection,
                 progress: dict) -> None:
    # Claim just this directory on the same filesystem. Do not recursively
    # remove a public path, or include new files that were never confirmed.
    _plain_folder(path)
    stage = Path(tempfile.mkdtemp(prefix=".backup-cleaning-", dir=path.parent))
    claimed = stage / path.name
    try:
        path.rename(claimed)
        try:
            _plain_folder(claimed)
            snapshot = _check_snapshot(claimed)
            _plain_folder(keeper)
            if (_revision(snapshot) != expected.revision or not retained.revision
                    or not still_current(keeper, retained.revision)):
                raise _stale()
            # Children first. A new child prevents rmdir; it is never swept up.
            for name, revision in reversed(snapshot.items()):
                entry = claimed / name
                if entry.resolve(strict=True) != entry or not entry.is_relative_to(claimed):
                    raise _stale()
                info = entry.lstat()
                if is_redirected(info):
                    raise _stale()
                if stat.S_ISDIR(revision[0]):
                    if entry_revision(info)[2:4] != revision[2:4]:
                        raise _stale()
                    entry.rmdir()
                else:
                    if entry_revision(info) != revision:
                        raise _stale()
                    entry.unlink()
                    progress["removed_bytes"] += info.st_size
            claimed.rmdir()
            progress["removed_count"] += 1
        except BaseException:
            # Restore visibility of any untouched or partially removed copy.
            # Never overwrite a new backup occupying its former name.
            if not os.path.lexists(path) and os.path.lexists(claimed):
                claimed.rename(path)
            raise
    finally:
        if not os.path.lexists(claimed):
            stage.rmdir()


def cleanup_backups(identity: dict, *, preview_token: str, confirm: bool) -> dict:
    if confirm is not True or not isinstance(preview_token, str) or not re.fullmatch("[0-9a-f]{64}", preview_token):
        raise BackupCleanupError("backup_cleanup_confirmation_required", "请先查看并确认本次清理范围。")
    plan = plan_backups(identity)
    token = plan.report["cleanup_token"]
    if not token or not hmac.compare_digest(token, preview_token):
        raise _stale()
    targets = [item for item in plan.report["items"] if item["duplicate_of"]]
    paths = {item["id"]: _backup_path(identity, item["id"]) for item in targets}
    if not targets or None in paths.values():
        raise _stale()
    result = {"schema_version": "backup_cleanup.v0.1", "removed_count": 0, "removed_bytes": 0,
              "status": "complete", "message": "重复备份已清理。"}
    with ExitStack() as locks:
        for root in sorted({path.parent for path in paths.values()}):
            locks.enter_context(_owner_lock(root))
        try:
            _recheck_scope(identity, plan)
            for item in targets:
                key, keep = item["id"], item["duplicate_of"]
                check, retained = plan.checks[key], plan.checks[keep]
                path = _validated_path(identity, key, check)
                keeper = _validated_path(identity, keep, retained)
                if (keeper == path or keeper.parent != path.parent or not check.content_key
                        or check.content_key != retained.content_key):
                    raise _stale()
                _remove_copy(path, check, keeper, retained, result)
        except (OSError, DataRecoveryError, ValueError, RuntimeError) as exc:
            if isinstance(exc, BackupCleanupError) and not result["removed_bytes"]:
                raise
            result.update(status="partial", message="清理中断，请核对最新占用后再决定是否继续。")
    result["remaining_count"] = len(targets) - result["removed_count"]
    return result
