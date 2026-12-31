"""Only abandoned imports are candidates. Absence from recent history is not permission to delete."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from . import asset_cleanup
from .content_editor import empty_content_edits

if TYPE_CHECKING:
    from .repository import Repository


class UnfinishedCleanupError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _inactive(value: str, cutoff: datetime) -> bool:
    try:
        return datetime.fromisoformat(value) <= cutoff
    except (ValueError, TypeError, OverflowError):
        # Includes timestamps without a timezone.
        return False


def _import_only(row: sqlite3.Row, cutoff: datetime, steps: list[str]) -> bool:
    from .repository import DEFAULT_PUBLICATION_DRAFT_METADATA

    if (row["status"] != "created" or row["selected_plan_id"] is not None
            or not isinstance(row["version"], int) or row["version"] < 1
            or not re.fullmatch("[a-zA-Z0-9_-]{1,128}", row["id"])
            or row["active_publication_revision_id"] is not None or row["selection_change_count"] != 0
            or row["last_error_json"] is not None or not row["title"].strip()
            or not _inactive(row["created_at"], cutoff) or not _inactive(row["updated_at"], cutoff)
            or (row["last_active_at"] is not None and not _inactive(row["last_active_at"], cutoff))):
        return False
    try:
        report = json.loads(row["input_summary_json"])["preflight_report"]
        if (report["status"] not in ("PASS", "REVIEW") or not isinstance(report["findings"], list)
                or not all(isinstance(f, dict) and f.get("code") for f in report["findings"])):
            return False
        for text, digest in (("markdown", "source_hash"), ("normalized_markdown", "normalized_hash")):
            source = row[text]
            if (not isinstance(source, str) or not source.strip() or report[digest] != row[digest]
                    or hashlib.sha256(source.encode()).hexdigest() != row[digest]):
                return False
        progress = json.loads(row["progress_json"])
        return (
            isinstance(progress, list)
            and [step["key"] for step in progress] == steps
            and progress[0]["status"] == "succeeded"
            and _inactive(progress[0]["started_at"], cutoff) and _inactive(progress[0]["finished_at"], cutoff)
            and all(step["status"] == "pending" and not step["started_at"] and not step["finished_at"]
                    for step in progress[1:])
            and json.loads(row["content_edits_json"]) == empty_content_edits()
            and json.loads(row["publication_draft_metadata_json"]) == DEFAULT_PUBLICATION_DRAFT_METADATA
        )
    except (ValueError, KeyError, TypeError, RecursionError):
        return False


def _blocked_tasks(db: sqlite3.Connection, cutoff: datetime) -> set[str]:
    # Even an inconsistent import with a dangling plan, delivery, or editing record must survive.
    blocked = {r[0] for r in db.execute("""
        SELECT task_id FROM artifacts UNION SELECT task_id FROM plan_revisions
        UNION SELECT task_id FROM image_slot_states UNION SELECT task_id FROM image_candidates
        UNION SELECT task_id FROM cover_candidates UNION SELECT task_id FROM publication_revisions
        UNION SELECT task_id FROM recent_article_component_summaries
        UNION SELECT task_id FROM draft_operations UNION SELECT task_id FROM draft_slots
        UNION SELECT resource_id FROM idempotency_records
          WHERE scope != 'task_create' OR resource_type != 'article_task'
    """)}
    for task_id, kind, timestamp in db.execute("""
        SELECT task_id, event_type, created_at FROM audit_events a
        WHERE NOT EXISTS (SELECT 1 FROM plans p WHERE p.task_id=a.task_id)
    """):
        if kind not in {"preflight_asset_replaced", "preflight_acknowledged"} or not _inactive(timestamp, cutoff):
            blocked.add(task_id)
    return blocked


def _image_size(repo: Repository, name: str, digest: str) -> int | None:
    # Only imports managed by this Workbench, never an original on the author's disk.
    if not re.fullmatch(r"preflight-[0-9a-f-]{36}\.(?:jpg|jpeg|webp|png|gif)", name):
        return None
    path = repo.image_asset_dir / name
    try:
        if path.resolve() != repo.image_asset_dir.parent.resolve() / repo.image_asset_dir.name / name:
            return None
        if repo._source_file_intact(name, digest):
            return path.stat().st_size
    except (OSError, RuntimeError):
        pass
    return None


def preview(repo: Repository, key: bytes) -> dict[str, Any]:
    """Caller owns a consistent SQLite snapshot. Sum original text and distinct imported image files."""
    db = repo.connection
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    steps = [step["key"] for step in repo._progress()]
    blocked = _blocked_tasks(db, cutoff)
    pending = {row[0].casefold() for row in db.execute("SELECT filename FROM pending_asset_cleanup WHERE revision_id=''")}
    signature = hmac.new(key, digestmod=hashlib.sha256)
    items = []
    total = total_bytes = 0
    known = True
    counted: set[str] = set()
    owners = None
    for row in db.execute("""
        SELECT t.*, a.last_active_at FROM tasks t LEFT JOIN unfinished_activity a ON a.task_id=t.id
        WHERE NOT EXISTS (SELECT 1 FROM plans p WHERE p.task_id=t.id)
        ORDER BY t.updated_at DESC, t.id DESC
    """):
        total += 1
        task_id = row["id"]
        if not isinstance(row["markdown"], str):
            known = False
            continue
        size = len(row["markdown"].encode("utf-8"))
        total_bytes += size
        eligible = task_id not in blocked and _import_only(row, cutoff, steps)
        images = []
        for asset in db.execute("""
            SELECT * FROM preflight_asset_replacements WHERE task_id=? ORDER BY asset_key
        """, (task_id,)):
            name = asset["output_filename"]
            asset_size = _image_size(repo, name, asset["output_sha256"])
            if asset_size is None:
                eligible = known = False
                continue
            size += asset_size
            if name not in counted:
                total_bytes += asset_size
                counted.add(name)
            if (name.casefold() in pending or not _inactive(asset["created_at"], cutoff)
                    or not _inactive(asset["updated_at"], cutoff)):
                eligible = False
            if owners is None:
                owners = asset_cleanup.image_owners(db)
            images.append((dict(asset), sorted(owners[name.casefold()])))
        if eligible:
            # Bind invisible changes too, without returning the body, filenames or hashes to the client.
            signature.update(json.dumps([dict(row), images], sort_keys=True, ensure_ascii=False).encode())
            items.append({"task_id": task_id, "title": row["title"], "updated_at": row["updated_at"],
                          "size_bytes": size})
    return {
        "schema_version": "unfinished_preview.v0.1", "total_count": total,
        "total_bytes": total_bytes if known else None, "protected_count": total - len(items),
        "items": items, "cleanup_token": signature.hexdigest() if items else None,
    }


def validate_confirmation(token: str, ids: list[str], confirm: bool) -> None:
    if (confirm is not True or not isinstance(token, str) or not re.fullmatch("[0-9a-f]{64}", token)
            or not isinstance(ids, list) or not 1 <= len(ids) <= 100
            or any(not isinstance(i, str) or not re.fullmatch("[a-zA-Z0-9_-]{1,128}", i) for i in ids)
            or len(set(ids)) != len(ids)):
        raise UnfinishedCleanupError("unfinished_confirmation_required", "请重新查看未完成稿并确认所选稿件。")


def cleanup(repo: Repository, key: bytes, token: str, ids: list[str], confirm: bool) -> dict[str, Any]:
    validate_confirmation(token, ids, confirm)
    db = repo.connection
    marks = ",".join("?" for _ in ids)
    try:
        with repo.lock, db:
            db.execute("BEGIN IMMEDIATE")
            current = preview(repo, key)
            if (not hmac.compare_digest(current["cleanup_token"] or "", token)
                    or not set(ids).issubset(item["task_id"] for item in current["items"])):
                raise UnfinishedCleanupError("unfinished_preview_changed", "未完成稿清单已变化，本次未清理。请重新选择。")
            # Don't queue a shared file even temporarily. retry() also checks for reuse after commit.
            images = set()
            owners = asset_cleanup.image_owners(db)
            selected = set(ids)
            for name, digest in db.execute(
                f"SELECT output_filename, output_sha256 FROM preflight_asset_replacements WHERE task_id IN ({marks})", ids
            ):
                if owners[name.casefold()] <= selected and name not in images:
                    db.execute("INSERT INTO pending_asset_cleanup VALUES ('', ?, ?)", (name, digest))
                    images.add(name)
            for table in ("preflight_asset_replacements", "audit_events"):
                db.execute(f"DELETE FROM {table} WHERE task_id IN ({marks})", ids)
            db.execute(f"DELETE FROM idempotency_records WHERE scope='task_create' AND resource_id IN ({marks})", ids)
            removed = db.execute(f"DELETE FROM tasks WHERE id IN ({marks})", ids).rowcount
            if removed != len(ids):
                raise UnfinishedCleanupError("unfinished_preview_changed", "清单已变化，本次未清理。请重新选择。")
    except sqlite3.Error as exc:
        raise UnfinishedCleanupError("unfinished_busy", "未能完成核对，本次未清理。请稍后重新统计。") from exc

    # The database is committed. A locked file stays in the durable queue; never replay task deletion.
    pending = 0
    if images:
        try:
            with repo.lock, db:
                db.execute("BEGIN IMMEDIATE")
                pending = len(asset_cleanup.retry(db, repo.image_asset_dir, repo.publication_asset_dir,
                                                  only_images=images))
        except sqlite3.Error:
            pending = len(images)
    message = f"已清理 {removed} 篇未完成稿"
    message += f"，仍有 {pending} 个文件待清理，工作台重启后会重试。" if pending else "。"
    return {
        "schema_version": "unfinished_cleanup.v0.1", "status": "partial" if pending else "completed",
        "removed_count": removed, "pending_asset_count": pending, "message": message,
    }
