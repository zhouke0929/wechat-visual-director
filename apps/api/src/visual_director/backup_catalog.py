"""Inventory the current workbench's backups. No user-supplied filesystem paths."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .backup_verification import (
    BackupInspection, inspect_backup, is_redirected, iter_backup_entries, read_upgrade_label, still_current,
    verify_data_backup,
)
from .data_recovery import DATASET_DIRECTORIES, _PENDING
from .upgrade_data import BACKUP_INFO


_NAME = re.compile(r"data-before-(?:(upgrade)-[0-9a-f]{32}|recovery-(\d{8}T\d{12}Z))")


def _roots(identity: dict[str, Any]) -> dict[str, Path]:
    if Path(identity["database_path"]).name == ":memory:":
        return {}
    roots = {"data": Path(identity["data_root"]).parent / "backups"}
    # On Windows the first migration can leave the previous copy beside the
    # program. Subsequent backups live beside the shared history.
    if identity["install_root"]:
        legacy = Path(identity["install_root"]) / "backups"
        if legacy != roots["data"]:
            roots["install"] = legacy
    return roots


def _directory(path: Path) -> os.stat_result:
    info = path.lstat()
    if is_redirected(info) or not stat.S_ISDIR(info.st_mode):
        raise OSError("Not a plain backup directory")
    return info


def _size(root: Path) -> int | None:
    """Logical file bytes only. Don't follow links or report partial totals as exact."""
    try:
        return sum(info.st_size for _, info in iter_backup_entries(root) if stat.S_ISREG(info.st_mode))
    except OSError:
        return None


def _article_bytes(identity: dict) -> int | None:
    """Count owned files only. Never scan the DB's entire parent or open a live DB."""
    db = Path(identity["database_path"])
    root = Path(identity["data_root"])
    if db.name == ":memory:" or db.parent != root:
        return None
    try:
        _directory(root)
        if (root / _PENDING).exists():
            return None
        total = 0
        for suffix in ("", "-wal", "-journal", "-shm"):
            try:
                info = db.with_name(db.name + suffix).lstat()
            except FileNotFoundError:
                if suffix:
                    continue
                return None
            if is_redirected(info) or not stat.S_ISREG(info.st_mode):
                return None
            total += info.st_size
        for name in DATASET_DIRECTORIES:
            try:
                _directory(root / name)
            except FileNotFoundError:
                continue
            size = _size(root / name)
            if size is None:
                return None
            total += size
        return total
    except OSError:
        return None


def _label(root: Path, stamp: str | None, info: os.stat_result) -> dict:
    try:
        if stamp:
            created = datetime.strptime(stamp, "%Y%m%dT%H%M%S%fZ").replace(tzinfo=UTC)
            version = None
        else:
            created, version = read_upgrade_label(root / BACKUP_INFO)
        return {"timestamp": created.astimezone(UTC).isoformat(), "time_kind": "created", "source_version": version}
    except (ValueError, OSError, TypeError, KeyError, OverflowError):
        # The original UUID-only upgrade folders have no reliable creation date.
        return {"timestamp": datetime.fromtimestamp(info.st_mtime, UTC).isoformat(),
                "time_kind": "modified", "source_version": None}


def _detached(identity: dict[str, Any], path: Path) -> bool:
    # A developer may be running directly from a historical data directory.
    live = Path(identity["data_root"])
    return not (path.is_relative_to(live) or live.is_relative_to(path))


def list_backups(identity: dict[str, Any], *, include_host_skills: bool = True) -> dict:
    items, host_skills = [], []
    roots = _roots(identity)
    partial = False
    for owner, root in roots.items():
        try:
            _directory(root)
            paths = list(root.iterdir())
        except FileNotFoundError:
            continue
        except OSError:
            partial = True
            continue
        for path in paths:
            match = _NAME.fullmatch(path.name)
            try:
                if path.name.startswith(".backup-cleaning-"):
                    # An interrupted or in-flight cleanup is not an empty backup.
                    partial = True
                elif match:
                    info = _directory(path)
                    if not _detached(identity, path):
                        partial = True
                        continue
                    size = _size(path)
                    partial |= size is None
                    items.append({
                        "id": f"{owner}--{path.name}", "path": str(path),
                        "kind": "upgrade" if match[1] else "recovery", "size_bytes": size,
                        **_label(path, match[2], info),
                    })
                elif (include_host_skills and path.name == "host-skills" and identity["install_root"]
                      and root.parent == Path(identity["install_root"])):
                    _directory(path)
                    for folder in sorted(path.iterdir()):
                        if re.fullmatch(r"registration-[a-z0-9_]{8}", folder.name):
                            try:
                                _directory(folder)
                            except OSError:
                                partial = True
                                continue
                            size = _size(folder)
                            partial |= size is None
                            host_skills.append({"path": str(folder), "size_bytes": size})
            except (OSError, ValueError, OverflowError):
                partial = True
    items.sort(key=lambda item: (item["timestamp"], item["id"]), reverse=True)
    return {"items": items, "total_bytes": sum(item["size_bytes"] or 0 for item in items),
            "partial": partial, "host_skills": host_skills}


def _backup_path(identity: dict[str, Any], backup_id: str) -> Path | None:
    owner, _, name = backup_id.partition("--")
    root = _roots(identity).get(owner)
    if not root or not _NAME.fullmatch(name) or not _detached(identity, root / name):
        return None
    # Resolve against the fixed allowlist again; a listing is not authorization.
    try:
        _directory(root)
        _directory(root / name)
    except OSError:
        return None
    return root / name


def check_backup(identity: dict[str, Any], backup_id: str) -> dict | None:
    path = _backup_path(identity, backup_id)
    return verify_data_backup(path) if path else None


def locate_backup(identity: dict[str, Any], backup_id: str) -> dict | None:
    """Return one verified local path for the existing, separately confirmed recovery flow."""
    path = _backup_path(identity, backup_id)
    if not path or verify_data_backup(path)["status"] != "verified":
        return None
    return {"id": backup_id, "path": str(path)}


def _same_label(path: Path, item: dict) -> bool:
    try:
        stamp = _NAME.fullmatch(path.name)[2]
        label = _label(path, stamp, _directory(path))
        return all(item[key] == value for key, value in label.items())
    except (OSError, ValueError, OverflowError):
        return False


@dataclass(frozen=True)
class BackupPlan:
    report: dict
    checks: dict[str, BackupInspection]


def plan_backups(identity: dict[str, Any]) -> BackupPlan:
    """Build a fresh inventory, with internal file revisions kept out of the API."""
    catalog = list_backups(identity, include_host_skills=False)
    items = []
    checks = {}
    partial = catalog["partial"]
    for entry in catalog["items"]:
        item = {key: entry[key] for key in ("id", "kind", "timestamp", "time_kind", "source_version", "size_bytes")}
        item["duplicate_of"] = None
        items.append(item)
        path = _backup_path(identity, item["id"])
        if path is not None:
            check = inspect_backup(path, compare=True)
            item.update(check.result)
            if check.revision:
                checks[item["id"]] = check
        else:
            item.update(status="unavailable", task_count=None, reason="备份位置已变化或无法读取。")
            partial = True

    def recheck(item: dict) -> Path | None:
        nonlocal partial
        check = checks[item["id"]]
        path = _backup_path(identity, item["id"])
        if (not path or check.size_bytes != item["size_bytes"] or not _same_label(path, item)
                or not still_current(path, check.revision)):
            item.update(status="unavailable", task_count=None, size_bytes=None, reason="核验期间备份有变化，请重新检查。")
            partial = True
            return None
        return path

    # The catalog is newest-first. Only compare *verified* backups from the
    # same owner; the live database is never a substitute for a retained copy.
    groups = {}
    for item in items:
        if item["id"] in checks:
            path = recheck(item)
            key = checks[item["id"]].content_key
            if path and key:
                groups.setdefault((path.parent, key), []).append(item)
    for keeper, *others in groups.values():
        # The keeper may have disappeared while checking the other copies.
        if others and recheck(keeper):
            for item in others:
                item["duplicate_of"] = keeper["id"]
    duplicates = [item for item in items if item["duplicate_of"]]
    article_bytes = _article_bytes(identity)
    token = None
    if duplicates and not partial and article_bytes is not None:
        # Bind the displayed inventory, deletion set and keepers to this installation.
        # Editing the live article does not change any backup or grant new permissions.
        revisions = {key: (check.content_key, check.revision) for key, check in checks.items()}
        scope = ["backup-cleanup.v1", identity["fingerprint"], items, revisions]
        token = hashlib.sha256(json.dumps(scope, sort_keys=True).encode("ascii")).hexdigest()
    return BackupPlan({
        "schema_version": "backup_preview.v0.1", "items": items, "partial": partial,
        "article_bytes": article_bytes, "cleanup_token": token,
        "total_bytes": None if partial else catalog["total_bytes"],
        "verified_count": sum(item["status"] == "verified" for item in items),
        "duplicate_count": len(duplicates),
        "reclaimable_bytes": sum(item["size_bytes"] for item in duplicates),
    }, checks)


def preview_backups(identity: dict[str, Any]) -> dict:
    """Only return the public view. A token identifies a scope, not consent."""
    return plan_backups(identity).report
