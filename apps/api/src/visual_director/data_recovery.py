from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import uuid
from contextlib import ExitStack, closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterable


DATASET_DATABASE = "visual-director.db"
DATASET_DIRECTORIES = ("image-assets", "publication-assets", "theme-packs")
HISTORY_FILENAME = "install-history.json"
_ENTRIES = (DATASET_DATABASE, *DATASET_DIRECTORIES)
_PENDING = ".pending-recovery"
_LEASE = ".recovery-lock"


class DataRecoveryError(RuntimeError):
    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


def _lease(root: Path, *, exclusive: bool) -> sqlite3.Connection:
    """Hold a shared runtime or exclusive recovery lease outside the files being replaced."""
    root.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(root / _LEASE, timeout=0, check_same_thread=False)
    try:
        connection.execute("BEGIN EXCLUSIVE" if exclusive else "BEGIN")
        # BEGIN alone is deferred; the read actually takes the shared lock.
        connection.execute("SELECT count(*) FROM sqlite_master").fetchone()
    except sqlite3.Error as exc:
        connection.close()
        raise DataRecoveryError("dataset_busy", "数据仍在使用，请先停止工作台和其他恢复操作。") from exc
    return connection


class _RuntimeConnection(sqlite3.Connection):
    lease: sqlite3.Connection

    def close(self) -> None:
        super().close()
        self.lease.close()


def open_runtime_database(database_path: str) -> sqlite3.Connection:
    """Resolve a crash *before* SQLite can create or migrate a partial target."""
    path = Path(database_path)
    if path.name != DATASET_DATABASE:
        if database_path != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)
        return sqlite3.connect(database_path, check_same_thread=False)
    root = path.resolve().parent
    lease = _lease(root, exclusive=False)
    try:
        if (root / _PENDING).exists():
            # A second opener may have recovered the data before this lock upgrade.
            lease.close()
            with closing(_lease(root, exclusive=True)):
                _rollback_pending(root)
            lease = _lease(root, exclusive=False)
            if (root / _PENDING).exists():
                raise DataRecoveryError("dataset_busy", "有新的数据切换，请稍后重新启动。")
        database = sqlite3.connect(database_path, factory=_RuntimeConnection, check_same_thread=False)
        database.lease = lease
        return database
    except BaseException:
        lease.close()
        raise


@dataclass(frozen=True)
class DatasetInventory:
    root: Path
    database: Path
    exists: bool
    healthy: bool
    task_count: int
    latest_task_at: str | None
    database_bytes: int
    database_sha256: str | None
    image_asset_count: int
    publication_asset_count: int
    theme_pack_file_count: int
    sqlite_ok: bool = False
    is_product: bool = False
    articles_readable: bool = False
    export_ready: bool = False
    asset_issues: tuple[dict[str, str], ...] = ()
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "root": str(self.root),
            "database": str(self.database),
            "exists": self.exists,
            "healthy": self.healthy,
            "task_count": self.task_count,
            "latest_task_at": self.latest_task_at,
            "database_bytes": self.database_bytes,
            "database_sha256": self.database_sha256,
            "image_asset_count": self.image_asset_count,
            "publication_asset_count": self.publication_asset_count,
            "theme_pack_file_count": self.theme_pack_file_count,
            "sqlite_ok": self.sqlite_ok,
            "is_product": self.is_product,
            "articles_readable": self.articles_readable,
            "export_ready": self.export_ready,
            "asset_issues": list(self.asset_issues),
            "error": self.error,
        }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _file_count(root: Path) -> int:
    return sum(1 for path in root.rglob("*") if path.is_file()) if root.is_dir() else 0


def _sync_dir(root: Path) -> None:
    if os.name == "posix":
        fd = os.open(root, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _move(src: Path, dst: Path) -> None:
    # All transitions are in the same filesystem. Never fall back to copy-and-delete.
    src.replace(dst)
    _sync_dir(src.parent)
    _sync_dir(dst.parent)


def _rollback_pending(root: Path) -> None:
    """Restore only entries already moved. Both directions tolerate a second interruption."""
    marker = root / _PENDING
    if not marker.exists():
        return
    try:
        journal = json.loads(marker.read_text(encoding="ascii"))
        token = journal["token"]
        if not isinstance(token, str) or uuid.UUID(hex=token).hex != token:
            raise ValueError("invalid recovery token")
        previous = set(journal["entries"])
        digest = journal["digest"]
        if not previous.issubset(_ENTRIES) or not isinstance(digest, str) or len(digest) != 64:
            raise ValueError("invalid recovery inventory")
        work = root / f".recovery-{token}"
        new, old = work / "new", work / "old"
        if any(not folder.is_dir() or folder.resolve() != folder for folder in (work, new, old)):
            raise ValueError("invalid recovery directories")
        for name in reversed(_ENTRIES):
            if name == DATASET_DATABASE and name in previous:
                # Both the switch and rollback replace the database atomically:
                # the installed launcher checks for this file *before* startup.
                if (old / name).exists() and not (new / name).exists():
                    _move(old / name, root / name)
                continue
            # Every incoming entry exists at the start. Its absence means it was installed.
            if name in previous and not (old / name).exists():
                if not (root / name).exists() or not (new / name).exists():
                    raise ValueError("previous data missing")
                continue
            if not (new / name).exists():
                _move(root / name, new / name)
            if (old / name).exists():
                _move(old / name, root / name)
        if _inventory_digest(_fingerprint(root)) != digest:
            raise ValueError("incomplete rollback")
        marker.unlink()
        _sync_dir(root)
        shutil.rmtree(work, ignore_errors=True)
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, DataRecoveryError) as exc:
        raise DataRecoveryError(
            "recovery_rollback_pending", "上次数据切换尚未完成，已暂停读写。请解除文件占用后重试，勿删除备份。"
        ) from exc


def _article_checks(db: sqlite3.Connection, task_columns: set[str]) -> bool:
    # These fields predate the optional columns added by Repository on first open.
    if not {"account_id", "title", "article_type", "status", "history_window", "brand_profile_version",
            "fixed_footer_asset_version", "selected_plan_id", "version", "selection_change_count",
            "markdown", "source_hash", "input_summary_json", "progress_json", "last_error_json",
            "created_at"} <= task_columns:
        return False
    for task in db.execute("SELECT * FROM tasks"):
        if (not isinstance(task["markdown"], str) or not task["markdown"].strip()
                or not task["input_summary_json"] or not task["progress_json"]):
            return False
        for field in ("input_summary_json", "progress_json", "content_edits_json", "light_edits_json",
                      "publication_draft_metadata_json", "last_error_json"):
            if field in task_columns and task[field] is not None:
                if not isinstance(json.loads(task[field]), list if field in {"progress_json", "light_edits_json"} else dict):
                    return False
        if task["selected_plan_id"]:
            pair = db.execute(
                """SELECT p.plan_json, a.html FROM plans p JOIN artifacts a
                   ON a.id = p.artifact_id AND a.task_id = p.task_id AND a.plan_id = p.id
                   WHERE p.id = ? AND p.task_id = ?""", (task["selected_plan_id"], task["id"]),
            ).fetchone()
            if not pair or not pair["html"] or not isinstance(json.loads(pair["plan_json"]), dict):
                return False
        if "active_publication_revision_id" in task_columns and task["active_publication_revision_id"]:
            if not db.execute("SELECT 1 FROM publication_revisions WHERE id = ? AND task_id = ?",
                              (task["active_publication_revision_id"], task["id"])).fetchone():
                return False
    return True


def _asset_checks(root: Path, db: sqlite3.Connection, tables: set[str]) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []

    def check(directory: str, parts: tuple[str, ...], digest: str) -> None:
        if any(not p or not isinstance(p, str) or p in (".", "..") or Path(p).name != p for p in parts):
            issues.append({"path": directory, "reason": "unsafe_path"})
            return
        path = root.joinpath(directory, *parts)
        try:
            if path.resolve() != path:
                reason = "unsafe_path"
            elif not path.is_file():
                reason = "missing_file"
            elif _sha256(path) != digest:
                reason = "hash_mismatch"
            else:
                return
        except OSError:
            reason = "unreadable_file"
        issues.append({"path": path.relative_to(root).as_posix(), "reason": reason})

    for table in ("preflight_asset_replacements", "image_candidates", "cover_candidates"):
        if table not in tables:
            continue
        for row in db.execute(f"SELECT * FROM {table}"):
            check("image-assets", (row["output_filename"],), row["output_sha256"])
            if "raw_output_filename" in row.keys() and row["raw_output_filename"]:
                check("image-assets", (row["raw_output_filename"],), row["raw_output_sha256"])
    if "image_slot_states" in tables and "image_candidates" in tables:
        for row in db.execute(
            """SELECT s.image_slot_id FROM image_slot_states s LEFT JOIN image_candidates c
               ON c.id = s.selected_candidate_id AND c.task_id = s.task_id AND c.plan_id = s.plan_id
               AND c.image_slot_id = s.image_slot_id
               WHERE s.decision IN ('accepted','replaced') AND c.id IS NULL"""
        ):
            issues.append({"path": f'image-assets/{row[0]}', "reason": "missing_record"})
    frozen = {}
    if "publication_assets" in tables:
        for row in db.execute("SELECT revision_id, relative_filename, output_sha256 FROM publication_assets"):
            key = (row["revision_id"], row["relative_filename"])
            frozen[key] = row["output_sha256"]
            check("publication-assets", key, row["output_sha256"])
    if "publication_revisions" in tables:
        for revision in db.execute("SELECT id, asset_manifest_json FROM publication_revisions"):
            for asset in json.loads(revision["asset_manifest_json"])["items"]:
                key = (revision["id"], asset["relative_filename"])
                if frozen.get(key) != asset["output_sha256"]:
                    issues.append({"path": "publication-assets/" + "/".join(key), "reason": "missing_record"})
    return issues


def _read_uri(database: Path, immutable: bool) -> str:
    # Only a detached, checked backup can ignore SQLite journals and locks.
    # Ordinary inspection must still see committed changes in a live WAL.
    return database.as_uri() + ("?mode=ro&immutable=1" if immutable else "?mode=ro")


def inspect_dataset(root: Path, *, _verifying_switch: bool = False, _immutable: bool = False) -> DatasetInventory:
    root = root.expanduser().resolve()
    database = root / DATASET_DATABASE
    pending = not _verifying_switch and (root / _PENDING).exists()
    pending_error = "上次恢复尚未完成，请先重新启动工作台恢复原数据。"
    if not database.is_file():
        return DatasetInventory(
            root=root,
            database=database,
            exists=False,
            healthy=False,
            task_count=0,
            latest_task_at=None,
            database_bytes=0,
            database_sha256=None,
            image_asset_count=_file_count(root / "image-assets"),
            publication_asset_count=_file_count(root / "publication-assets"),
            theme_pack_file_count=_file_count(root / "theme-packs"),
            error=pending_error if pending else None,
        )

    task_count = 0
    latest_task_at: str | None = None
    healthy = sqlite_ok = is_product = articles_readable = False
    issues: list[dict[str, str]] = []
    error: str | None = None
    size = 0
    digest = None
    try:
        size, digest = database.stat().st_size, _sha256(database)
        uri = _read_uri(database, _immutable)
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            sqlite_ok = db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            columns = {table: {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
                       for table in ("tasks", "plans", "artifacts")}
            is_product = (
                {"tasks", "plans", "artifacts"} <= tables
                and {"id", "updated_at"} <= columns["tasks"]
                and {"id", "task_id", "artifact_id", "plan_json"} <= columns["plans"]
                and {"id", "task_id", "plan_id", "html"} <= columns["artifacts"]
            )
            if sqlite_ok and is_product:
                task_count, latest_task_at = db.execute("SELECT COUNT(*), MAX(updated_at) FROM tasks").fetchone()
                articles_readable = _article_checks(db, columns["tasks"])
                issues = _asset_checks(root, db, tables)
                if issues:
                    error = "配套图片缺失、损坏或无法核对，请检查清单。"
                elif not articles_readable:
                    error = "文章或已选方案不完整，无法读取。"
                healthy = articles_readable and not issues
            elif not tables and sqlite_ok:
                # The installer creates an empty SQLite placeholder before the first launch.
                healthy = True
            else:
                error = "不是本产品的文章库。" if sqlite_ok else "SQLite 完整性检查未通过。"
    except (sqlite3.Error, OSError, ValueError, TypeError, IndexError, KeyError):
        error = "数据库、文章或配套资产记录无法读取。"
    if pending:
        healthy = False
        error = pending_error

    return DatasetInventory(
        root=root,
        database=database,
        exists=True,
        healthy=healthy,
        task_count=int(task_count),
        latest_task_at=str(latest_task_at) if latest_task_at else None,
        database_bytes=size,
        database_sha256=digest,
        sqlite_ok=sqlite_ok,
        is_product=is_product,
        articles_readable=articles_readable,
        export_ready=healthy and articles_readable,
        asset_issues=tuple(issues),
        image_asset_count=_file_count(root / "image-assets"),
        publication_asset_count=_file_count(root / "publication-assets"),
        theme_pack_file_count=_file_count(root / "theme-packs"),
        error=error,
    )


def _read_history_candidates(history_file: Path | None) -> list[Path]:
    if history_file is None:
        return []
    try:
        # Windows PowerShell 5 writes a BOM for -Encoding UTF8.
        payload = json.loads(history_file.read_text(encoding="utf-8-sig"))
        if not isinstance(payload, dict) or not isinstance(payload.get("installations", []), list):
            raise ValueError
        entries = [*payload.get("installations", [])]
        if "data_root" in payload:
            entries.insert(0, payload)
        if not entries or any(
            not isinstance(item, dict) or not isinstance(item.get("data_root"), str)
            or not item["data_root"].strip() or "\x00" in item["data_root"]
            for item in entries
        ):
            raise ValueError
        return [Path(item["data_root"]).expanduser() for item in entries]
    except FileNotFoundError:
        return []
    except (OSError, ValueError, RuntimeError) as exc:
        raise DataRecoveryError("install_history_invalid", "安装历史无法读取，请先核对原安装位置。") from exc


def candidate_data_roots(
    *,
    active_root: Path,
    project_root: Path,
    history_file: Path | None = None,
    explicit: Iterable[Path] = (),
) -> list[Path]:
    home = Path.home()
    candidates = [
        active_root,
        project_root / "apps" / "api" / "data",
        home / "wechat-visual-director" / "apps" / "api" / "data",
        home / "Documents" / "wechat-visual-director" / "apps" / "api" / "data",
    ]
    candidates.extend(_read_history_candidates(history_file))
    candidates.extend(explicit)
    result: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        resolved = candidate.expanduser().resolve()
        key = os.path.normcase(str(resolved))
        if key not in seen:
            seen.add(key)
            result.append(resolved)
    return result


def scan_datasets(
    *,
    active_root: Path,
    project_root: Path,
    history_file: Path | None = None,
    explicit: Iterable[Path] = (),
) -> list[DatasetInventory]:
    return [
        inspect_dataset(root)
        for root in candidate_data_roots(
            active_root=active_root,
            project_root=project_root,
            history_file=history_file,
            explicit=explicit,
        )
    ]


def _copy_dataset(source: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    if (source / DATASET_DATABASE).is_file():
        with closing(sqlite3.connect((source / DATASET_DATABASE).as_uri() + "?mode=ro", uri=True)) as src, \
                closing(sqlite3.connect(destination / DATASET_DATABASE)) as dst:
            src.backup(dst)
    for directory in DATASET_DIRECTORIES:
        source_dir = source / directory
        target_dir = destination / directory
        if target_dir.exists():
            shutil.rmtree(target_dir)
        if source_dir.is_dir():
            shutil.copytree(source_dir, target_dir)
        else:
            target_dir.mkdir(parents=True, exist_ok=True)


def _fingerprint(root: Path, *, _immutable: bool = False) -> dict[str, str]:
    """Compare content, not SQLite header bytes (backup changes the change counter)."""
    files = {}
    for entry in _ENTRIES:
        path = root / entry
        wrong_type = path.exists() and not (path.is_file() if entry == DATASET_DATABASE else path.is_dir())
        if path.resolve() != path or wrong_type:
            raise DataRecoveryError("unsafe_dataset_path", "恢复目录包含重定向或同名文件冲突，请改用独立的本地副本。")
        if entry == DATASET_DATABASE:
            if path.is_file():
                digest = hashlib.sha256()
                with closing(sqlite3.connect(_read_uri(path, _immutable), uri=True, timeout=0)) as db:
                    db.execute("BEGIN")
                    for line in db.iterdump():
                        digest.update(line.encode("utf-8") + b"\n")
                files[entry] = digest.hexdigest()
            continue
        for item in path.rglob("*"):
            if item.resolve() != item:
                raise DataRecoveryError("unsafe_dataset_path", "恢复素材包含重定向，请改用独立的本地副本。")
            if item.is_file():
                files[item.relative_to(root).as_posix()] = _sha256(item)
    return files


def _inventory_digest(files: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode("ascii")).hexdigest()


def _stage_and_switch(source: DatasetInventory, target: DatasetInventory, backup: Path | None) -> DatasetInventory:
    root = target.root
    token = uuid.uuid4().hex
    work = root / f".recovery-{token}"
    new, old = work / "new", work / "old"
    marker = root / _PENDING
    work.mkdir()
    old.mkdir()
    try:
        original = _fingerprint(root)
        incoming = _fingerprint(source.root)
        if backup:
            temporary = backup.with_name(f".backup-{token}")
            temporary.mkdir(parents=True)
            try:
                _copy_dataset(root, temporary)
                if _fingerprint(temporary) != original:
                    raise DataRecoveryError("backup_verification_failed", "旧数据备份校验失败，未切换数据。")
                temporary.rename(backup)
                _sync_dir(backup.parent)
            finally:
                shutil.rmtree(temporary, ignore_errors=True)
        _copy_dataset(source.root, new)
        staged = inspect_dataset(new)
        if not staged.export_ready or _fingerprint(new) != incoming or _fingerprint(source.root) != incoming:
            raise DataRecoveryError("staging_verification_failed", "恢复暂存数据校验失败，未切换数据。")
        if _fingerprint(root) != original:
            raise DataRecoveryError("dataset_busy", "备份期间目标内容发生了变化，请暂停编辑后重试。")
        if target.exists:
            # Keep the public DB filename continuously present, including during rollback.
            saved = old / DATASET_DATABASE
            shutil.copy2(target.database, saved)
            if _sha256(saved) != target.database_sha256:
                raise DataRecoveryError("dataset_busy", "原数据库已变化，未切换数据。")
            _sync_dir(old)

        # Publish the rollback marker before the first rename. Each incoming entry
        # exists even for a text-only dataset, so rollback can infer progress.
        with (work / "pending").open("x", encoding="ascii") as journal:
            json.dump({"token": token, "entries": [name for name in _ENTRIES if (root / name).exists()],
                       "digest": _inventory_digest(original)}, journal)
            journal.flush()
            os.fsync(journal.fileno())
        _sync_dir(new)
        os.replace(work / "pending", marker)
        _sync_dir(root)
        for name in _ENTRIES:
            if name != DATASET_DATABASE and (root / name).exists():
                _move(root / name, old / name)
            _move(new / name, root / name)
        recovered = inspect_dataset(root, _verifying_switch=True)
        if not recovered.export_ready or recovered.database_sha256 != staged.database_sha256 or _fingerprint(root) != incoming:
            raise DataRecoveryError("recovery_verification_failed", "新数据校验失败，正在恢复旧数据。")
        marker.unlink()
        _sync_dir(root)
        return recovered
    except Exception:
        _rollback_pending(root)
        raise
    finally:
        # A hard interruption leaves the marker and both sides for startup recovery.
        if not marker.exists():
            shutil.rmtree(work, ignore_errors=True)


def recover_dataset(
    *,
    source_root: Path,
    target_root: Path,
    backup_root: Path,
    activate: bool = False,
    confirmed: bool = False,
) -> dict[str, Any]:
    source = inspect_dataset(source_root)
    target_root = target_root.expanduser().resolve()
    backup_root = backup_root.expanduser().resolve()
    if not source.export_ready or (source.root / _PENDING).exists():
        raise DataRecoveryError(
            "invalid_source_dataset",
            source.error or "来源不是完整的文章库，未切换数据。",
            details={"source": source.as_dict()},
        )
    if source.root == target_root:
        raise DataRecoveryError("same_data_root", "来源与目标数据目录相同")
    if (source.root.is_relative_to(target_root) or target_root.is_relative_to(source.root)
            or backup_root.is_relative_to(target_root) or backup_root.is_relative_to(source.root)):
        raise DataRecoveryError("overlapping_data_roots", "来源、目标与备份目录不能互相覆盖。")
    try:
        with ExitStack() as locks:
            # A historical or read-only backup has no lease. Do not create files in it.
            if (source.root / _LEASE).is_file():
                locks.enter_context(closing(_lease(source.root, exclusive=True)))
            locks.enter_context(closing(_lease(target_root, exclusive=True)))
            _rollback_pending(target_root)
            target = inspect_dataset(target_root)
            return _recover_locked(source, target, backup_root, activate, confirmed)
    except (sqlite3.Error, OSError) as exc:
        raise DataRecoveryError("recovery_failed", "数据切换未完成，已保留原数据。请确认服务停止、文件未被占用。") from exc


def _recover_locked(source: DatasetInventory, target: DatasetInventory, backup_root: Path,
                    activate: bool, confirmed: bool) -> dict[str, Any]:
    target_has_assets = bool(target.image_asset_count or target.publication_asset_count or target.theme_pack_file_count)
    target_has_content = target.task_count > 0 or target_has_assets or (target.exists and not target.healthy)
    if target_has_content and not activate:
        raise DataRecoveryError(
            "target_has_tasks" if target.task_count > 0 else "target_has_assets",
            "目标数据中已有任务或素材（含自定义主题），不能直接覆盖；请显式确认后再恢复",
            details={"source": source.as_dict(), "target": target.as_dict(), "requires": ["--activate", "--yes"]},
        )
    if target_has_content and not confirmed:
        raise DataRecoveryError(
            "confirmation_required",
            "激活历史数据前必须显式确认",
            details={"requires": "--yes"},
        )

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    backup_dir = backup_root / f"data-before-recovery-{stamp}" if target.exists or target_has_assets else None
    if target.exists:
        # Also detect older runtimes and non-cooperating SQLite writers.
        try:
            with closing(sqlite3.connect(target.database.as_uri() + "?mode=rw", uri=True, timeout=0)) as db:
                db.execute("BEGIN EXCLUSIVE")
        except sqlite3.Error as exc:
            raise DataRecoveryError("dataset_busy", "无法独占目标库，请先停止所有写入。") from exc
    if any((target.root / (DATASET_DATABASE + suffix)).exists() for suffix in ("-wal", "-shm", "-journal")):
        raise DataRecoveryError("dataset_busy", "目标数据库仍有事务文件，请先安全关闭工作台。")
    recovered = _stage_and_switch(source, target, backup_dir)
    return {
        "source": source.as_dict(),
        "previous_target": target.as_dict(),
        "recovered": recovered.as_dict(),
        "backup_root": str(backup_dir) if backup_dir else None,
        "mode": "activate" if target_has_content else "migrate",
    }
