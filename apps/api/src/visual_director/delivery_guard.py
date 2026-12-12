"""Version the inputs an author actually sees, not the whole review queue."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from typing import Any

from .publication import hash_json


@dataclass(frozen=True)
class DeliverySnapshot:
    task: dict[str, Any]
    plan: dict[str, Any] | None
    replacements: list[dict[str, Any]]
    states: list[dict[str, Any]]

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
            if state["decision"] not in {"accepted", "replaced"}:
                continue
            selected_id = state["selected_candidate_id"]
            digest = next((c["output_sha256"] for c in state["candidates"]
                           if c["id"] == selected_id), None)
            adopted.append((state["image_slot_id"], selected_id, digest))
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
