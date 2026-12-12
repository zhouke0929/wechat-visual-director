"""Read-only checks for a single detached data backup; never open the runtime."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .data_recovery import (
    DATASET_DATABASE, DATASET_DIRECTORIES, DataRecoveryError, _PENDING, _fingerprint,
    _inventory_digest, _sha256, inspect_dataset,
)
from .upgrade_data import BACKUP_INFO, backup_version


def is_redirected(info: os.stat_result) -> bool:
    """Use lstat results: Windows junctions aren't necessarily named symlinks."""
    return (
        stat.S_ISLNK(info.st_mode)
        or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        or (stat.S_ISREG(info.st_mode) and info.st_nlink > 1)
    )


def read_upgrade_label(path: Path) -> tuple[datetime, str | None]:
    """Recognize only the optional metadata emitted by backup_upgrade_data."""
    info = path.lstat()
    if is_redirected(info) or not stat.S_ISREG(info.st_mode) or info.st_size > 1024:
        raise ValueError
    label = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(label, dict) or set(label) != {"created_at", "source_version"}:
        raise ValueError
    created = datetime.fromisoformat(label["created_at"])
    version = backup_version(label["source_version"])
    if not created.tzinfo or (label["source_version"] is not None and version is None):
        raise ValueError
    return created, version


def iter_backup_entries(root: Path) -> Iterator[tuple[Path, os.stat_result]]:
    """Fail closed on links, special files and unreadable subtrees, including custom themes."""
    pending = [root]
    while pending:
        folder = pending.pop()
        info = folder.lstat()
        if is_redirected(info) or not stat.S_ISDIR(info.st_mode):
            raise OSError("Unsafe backup directory")
        for item in folder.iterdir():
            # On Windows DirEntry.stat() omits the hard link count.
            info = item.lstat()
            if is_redirected(info) or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                raise OSError("Unsafe backup entry")
            if stat.S_ISDIR(info.st_mode):
                pending.append(item)
            yield item, info


def _unavailable(reason: str) -> dict:
    return {"status": "unavailable", "task_count": None, "reason": reason}


@dataclass(frozen=True)
class BackupInspection:
    # Only result is public. Never return file names, hashes or database content.
    result: dict
    content_key: str | None = None
    revision: str | None = None
    size_bytes: int | None = None


def entry_revision(info: os.stat_result) -> tuple[int, ...]:
    return info.st_mode, info.st_size, info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns


def _check_snapshot(root: Path) -> dict[str, tuple[int, ...]]:
    directories = {root / name for name in DATASET_DIRECTORIES}
    journals = {root / (DATASET_DATABASE + suffix) for suffix in ("-wal", "-journal")}
    sqlite_files = journals | {root / DATASET_DATABASE, root / (DATASET_DATABASE + "-shm")}
    snapshot = {}
    for item, info in iter_backup_entries(root):
        if item in sqlite_files and not stat.S_ISREG(info.st_mode):
            raise ValueError
        if item in directories and not stat.S_ISDIR(info.st_mode):
            raise ValueError
        if item == root / _PENDING or (item in journals and info.st_size):
            raise DataRecoveryError("unsettled_backup", "备份中有未完成的事务，暂时无法核验。")
        snapshot[item.relative_to(root).as_posix()] = entry_revision(info)
    return snapshot


def _revision(snapshot: dict[str, tuple[int, ...]]) -> str:
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode("ascii")).hexdigest()


def still_current(root: Path, revision: str) -> bool:
    """Recheck earlier results after the rest of the catalog has been scanned."""
    try:
        return _revision(_check_snapshot(root)) == revision
    except (OSError, DataRecoveryError, ValueError):
        return False


def _content_key(root: Path, snapshot: dict[str, tuple[int, ...]], files: dict[str, str],
                 database_sha: str | None) -> str | None:
    # A recovery reads SQLite logically. A cleanup recommendation must be
    # stricter: require identical DB bytes, including values not in iterdump.
    if not database_sha or DATASET_DATABASE not in files:
        return None
    files[DATASET_DATABASE] = database_sha
    for name, (mode, size, *_) in snapshot.items():
        if name in files:
            continue
        if stat.S_ISDIR(mode) and name.partition("/")[0] in DATASET_DIRECTORIES:
            files[name + "/"] = ""
        elif name == BACKUP_INFO and root.name.startswith("data-before-upgrade-"):
            # Ignore only a known upgrade label. Unknown metadata could be user data.
            try:
                read_upgrade_label(root / name)
            except (ValueError, TypeError):
                return None
        elif name == DATASET_DATABASE + "-shm":
            files[name] = _sha256(root / name)
        elif name not in (DATASET_DATABASE + "-wal", DATASET_DATABASE + "-journal") or size:
            # Extra top-level files or anything the recovery walker skipped.
            return None
    return _inventory_digest(files)


def inspect_backup(root: Path, *, compare: bool = False) -> BackupInspection:
    try:
        before = _check_snapshot(root)
        inventory = inspect_dataset(root, _immutable=True)
        if not inventory.exists or (inventory.healthy and not inventory.is_product):
            return BackupInspection({"status": "incomplete", "task_count": None, "reason": "未找到可恢复的文章库。"})
        if not inventory.sqlite_ok or not inventory.is_product:
            return BackupInspection(_unavailable("不是本产品的文章库，或数据库无法读取。"))
        if not inventory.export_ready:
            reason = "配套图片缺失或损坏。" if inventory.asset_issues else "文章、方案或素材记录不完整。"
            return BackupInspection({"status": "incomplete", "task_count": inventory.task_count, "reason": reason})
        # Recovery also needs to read unreferenced files, including custom themes.
        files = _fingerprint(inventory.root, _immutable=True)
        key = _content_key(root, before, files, inventory.database_sha256) if compare else None
        if _check_snapshot(root) != before:
            return BackupInspection(_unavailable("核验期间备份有变化，请稍后重试。"))
        result = {"status": "verified", "task_count": inventory.task_count, "reason": None}
        if not compare:
            return BackupInspection(result)
        size = sum(size for mode, size, *_ in before.values() if stat.S_ISREG(mode))
        return BackupInspection(result, key, _revision(before), size)
    except DataRecoveryError as exc:
        if exc.code == "unsettled_backup":
            return BackupInspection(_unavailable(exc.message))
    except (OSError, sqlite3.Error, RuntimeError, ValueError, TypeError, IndexError, KeyError, OverflowError):
        pass
    return BackupInspection(_unavailable("备份包含链接、异常文件或无法读取的内容。"))


def verify_data_backup(root: Path) -> dict:
    return inspect_backup(root).result
