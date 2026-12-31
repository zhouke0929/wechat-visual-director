"""Freeze the edition the author reviewed, independent of the HTTP response."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .delivery_guard import DeliverySnapshot, VersionConflictError
from .publication import hash_json, sha256_text, structure_hash
from .repository import Repository


@dataclass(frozen=True)
class FreezeRequest:
    task_id: str
    expected_task_version: int
    expected_content_revision: int | None
    metadata: dict[str, Any]
    expected_delivery_guard: dict[str, Any] | None

    @property
    def request_hash(self) -> str:
        # Historical clients omitted the guard; their retry keys must still replay.
        fields = {
            "task_id": self.task_id,
            "expected_task_version": self.expected_task_version,
            "expected_content_revision": self.expected_content_revision,
            "metadata": self.metadata,
        }
        if self.expected_delivery_guard:
            fields["expected_delivery_guard"] = self.expected_delivery_guard
        return hash_json(fields)

    def check_preview(self, snapshot: DeliverySnapshot) -> None:
        if self.expected_delivery_guard and (
            snapshot.guard != self.expected_delivery_guard
            or snapshot.task["publication_draft_metadata"] != self.metadata
        ):
            raise VersionConflictError("稿件或交付信息已在其他位置更新，请查看新版后再保存。")


class PublicationBlocked(Exception):
    def __init__(self, readiness: dict[str, Any]) -> None:
        super().__init__("当前工作版本尚未满足冻结条件")
        self.details = {"blockers": readiness["blockers"], "checks": readiness["checks"]}


def freeze_publication(
    repository: Repository,
    request: FreezeRequest,
    *,
    idempotency_key: str,
    operator_id: str,
    prepare: Callable[..., tuple[dict[str, Any], dict[str, Any] | None]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Replay before preparing; repository repeats the guard under its write lock."""
    task_id = request.task_id
    request_hash = request.request_hash
    replay = repository.get_idempotent_resource(
        scope="freeze", idempotency_key=idempotency_key, request_hash=request_hash,
    )
    if replay:
        return repository.get_publication_revision(replay[1]), repository.get_task(task_id)

    readiness, prepared = prepare(task_id, freeze=request)
    if not readiness["ready"] or prepared is None:
        raise PublicationBlocked(readiness)
    snapshot = prepared["snapshot"]
    task = snapshot.task
    plan = prepared["plan"]
    snapshot.require_freeze_version(
        request.expected_task_version, request.expected_content_revision,
        plan_id=plan["id"], plan_revision=plan["revision"],
    )
    revision_id = str(uuid.uuid4())
    extension_by_type = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}
    stored_assets: list[dict[str, Any]] = []
    manifest_items: list[dict[str, Any]] = []
    for source in prepared["assets"]:
        asset_id = str(uuid.uuid4())
        extension = extension_by_type.get(source["content_type"], Path(source.get("path", "")).suffix.lower())
        relative_filename = f"{asset_id}{extension}"
        stored = {
            **source,
            "id": asset_id,
            "relative_filename": relative_filename,
        }
        stored_assets.append(stored)
        manifest_items.append(
            {
                key: value
                for key, value in stored.items()
                if key not in {"content", "path", "source_url"}
            }
        )
    metadata = {
        "title": task["title"],
        **request.metadata,
    }
    manifest = {"schema_version": "publication_asset_manifest.v0.1", "items": manifest_items}
    revision_payload = {
        "id": revision_id,
        "plan_id": plan["id"],
        "plan_revision": plan["revision"],
        "normalized_hash": hash_json(
            {
                "base_normalized_hash": task["normalized_hash"],
                "title": task["title"],
                "content_edits": task["content_edits"],
            }
        ),
        "preflight_report_hash": hash_json(prepared["report"]),
        "visual_plan": plan,
        "visual_plan_hash": hash_json(plan),
        "frozen_html": prepared["frozen_html"],
        "frozen_html_hash": sha256_text(prepared["frozen_html"]),
        "structure_hash": structure_hash(prepared["frozen_html"]),
        "metadata": metadata,
        "metadata_hash": hash_json(metadata),
        "asset_manifest": manifest,
        "asset_manifest_hash": hash_json(manifest),
        "compatibility_report": prepared["compatibility_report"],
        "compatibility_report_hash": hash_json(prepared["compatibility_report"]),
        "frozen_by": operator_id,
    }
    return repository.create_publication_revision(
        task_id=task_id,
        expected_task_version=request.expected_task_version,
        expected_content_revision=request.expected_content_revision,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        revision=revision_payload,
        assets=stored_assets,
        expected_commit_key=snapshot.commit_key,
    )
