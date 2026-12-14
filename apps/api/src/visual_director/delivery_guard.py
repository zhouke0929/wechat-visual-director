"""Version the inputs an author actually sees, not the whole review queue."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from typing import Any

from .image_selection import adopted_candidate, is_adopted
from .publication import hash_json


class VersionConflictError(RuntimeError):
    """The caller's view is no longer the edition being read or saved."""


@dataclass(frozen=True)
class DeliverySnapshot:
    task: dict[str, Any]
    plan: dict[str, Any] | None
    replacements: list[dict[str, Any]]
    states: list[dict[str, Any]]

    def matches_body(self, proof: dict[str, Any]) -> bool:
        """Copy and edit exclude the cover. Older clipboard clients omit only the hash."""
        guard = self.guard
        return bool(guard and all(guard[key] == proof.get(key) for key in
                                 ("task_id", "plan_id", "plan_revision", "content_revision"))
                    and (proof.get("body_hash") is None or proof["body_hash"] == guard["body_hash"]))

    def require_freeze_version(self, task_version: int, content_revision: int | None, *,
                               plan_id: str, plan_revision: int) -> None:
        """Run on the rendering snapshot and again inside the commit transaction."""
        if self.task["version"] != task_version:
            raise VersionConflictError("任务已被更新，请刷新后重试")
        if (not self.plan or self.plan["id"] != plan_id or self.plan["revision"] != plan_revision):
            raise VersionConflictError("方案已在其他位置更新，请读取最新方案后再冻结")
        if (content_revision is not None
                and int(self.task["content_edits"].get("revision") or 0) != content_revision):
            raise VersionConflictError("正文仍有较新的自动保存结果，请刷新后再冻结")

    @cached_property
    def guard(self) -> dict[str, Any] | None:
        plan = self.plan
        if not plan:
            return None
        task = self.task
        identity = {
            "task_id": task["id"],
            "plan_id": plan["id"],
            "plan_revision": plan["revision"],
            "content_revision": int(task["content_edits"].get("revision") or 0),
        }
        # Image revision also increments on a new, unselected candidate. Only
        # compare the image at each actual position, including repeated uses.
        adopted = []
        for state in self.states:
            if not is_adopted(state):
                continue
            candidate = adopted_candidate(state)
            adopted.append((state["image_slot_id"], state.get("selected_candidate_id"),
                            candidate["output_sha256"] if candidate else None))
        source = [(r["block_id"], r["id"], r["output_sha256"])
                  for r in self.replacements if r["asset_role"] == "body_image"]
        cover = [(r["id"], r["output_sha256"])
                 for r in self.replacements if r["asset_role"] == "cover"]
        return {
            **identity,
            "body_hash": hash_json({
                **identity,
                "artifact": plan["preview_artifact_id"],
                "title": task["title"],
                "source": task["normalized_hash"],
                "edits": task["content_edits"],
                "original_images": source,
                "adopted_images": adopted,
            }),
            "cover_hash": hash_json(cover),
        }

    @property
    def commit_key(self) -> str:
        # Autosaved metadata does not bump task.version. It can change even
        # between preparing the immutable package and opening the write lock.
        return hash_json([self.guard, self.task["publication_draft_metadata"]])
