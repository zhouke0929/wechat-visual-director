"""Durable, per-file cleanup. Caller holds a database write transaction."""
from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path


def queue_tasks(db: sqlite3.Connection, task_ids: list[str]) -> None:
    placeholders = ",".join("?" for _ in task_ids)
    for table, prefix in (("image_candidates", ""), ("image_candidates", "raw_"),
                          ("preflight_asset_replacements", ""), ("cover_candidates", "")):
        db.execute(
            f"""INSERT OR IGNORE INTO pending_asset_cleanup
            SELECT '', {prefix}output_filename, {prefix}output_sha256 FROM {table}
            WHERE task_id IN ({placeholders}) AND {prefix}output_filename IS NOT NULL""",
            task_ids,
        )
    db.execute(
        f"""INSERT OR IGNORE INTO pending_asset_cleanup
        SELECT a.revision_id, a.relative_filename, a.output_sha256 FROM publication_assets a
        JOIN publication_revisions r ON r.id = a.revision_id WHERE r.task_id IN ({placeholders})""",
        task_ids,
    )


def _safe_name(value: str) -> bool:
    return bool(value and value not in (".", "..") and Path(value).name == value
                and not any(c in value for c in (":", "/", "\\", "\x00")))


def _remove(root: Path, revision: str, name: str, digest: str) -> None:
    if not _safe_name(name) or (revision and not _safe_name(revision)):
        raise ValueError("Invalid asset name")
    folder = root / revision if revision else root
    path = folder / name
    # The database may have been moved. Do not follow symlinks or junctions
    # within a restored dataset and never recursively remove a revision folder.
    if path.resolve() != root.parent.resolve() / root.name / revision / name or path.is_symlink():
        raise ValueError("Redirected asset")
    try:
        if not path.is_file():
            path.stat()
            raise ValueError("Not a regular asset")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise ValueError("Asset changed")
        path.unlink()
    except FileNotFoundError:
        pass
    if revision and folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()


def image_owners(db: sqlite3.Connection) -> dict[str, set[str]]:
    # Include historical cross-task reuse, even if only a raw source still points to the file.
    owners: dict[str, set[str]] = {}
    for task_id, filename in db.execute(
        """SELECT task_id, output_filename FROM image_candidates
           UNION ALL SELECT task_id, raw_output_filename FROM image_candidates WHERE raw_output_filename IS NOT NULL
           UNION ALL SELECT task_id, output_filename FROM preflight_asset_replacements
           UNION ALL SELECT task_id, output_filename FROM cover_candidates"""
    ):
        owners.setdefault(Path(filename).name.casefold(), set()).add(task_id)
    return owners


def retry(db: sqlite3.Connection, images: Path, publications: Path,
          *, only_images: set[str] | None = None) -> list[str]:
    jobs = db.execute("SELECT revision_id, filename, sha256 FROM pending_asset_cleanup").fetchall()
    if only_images is not None:
        jobs = [row for row in jobs if not row[0] and row[1] in only_images]
    if not jobs:
        return []
    # Use case-insensitive matching also on volumes where SQLite's equality
    # could miss a shared file (Windows and common macOS installations).
    retained = image_owners(db)
    active = {row[0].casefold() for row in db.execute("SELECT id FROM publication_revisions")}
    warnings = []
    for revision, filename, digest in jobs:
        shared = revision.casefold() in active if revision else filename.casefold() in retained
        if not shared:
            try:
                _remove(publications if revision else images, revision, filename, digest)
            except (OSError, ValueError, RuntimeError):
                warnings.append(filename)
                continue
        db.execute("DELETE FROM pending_asset_cleanup WHERE revision_id = ? AND filename = ?", (revision, filename))
    return warnings
