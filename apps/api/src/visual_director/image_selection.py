"""Resolve adopted images from one task/plan snapshot, never by filename or URL."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, NamedTuple


def slot_decision(state: dict[str, Any]) -> str | None:
    # A later generation can change status without changing the author's choice.
    # Only old states lack a decision.
    return state.get("decision") or state.get("status")


def is_adopted(state: dict[str, Any]) -> bool:
    return slot_decision(state) in {"accepted", "replaced"}


def adopted_candidate(state: dict[str, Any]) -> dict[str, Any] | None:
    selected = state.get("selected_candidate_id")
    if not selected or not is_adopted(state):
        return None
    # Legacy render-only states embed a candidate without its own owner fields.
    # Live rows carry all three; an explicit contradiction is never eligible.
    for candidate in state["candidates"]:
        if candidate["id"] == selected and all(
            key not in candidate or candidate[key] == state.get(key)
            for key in ("task_id", "plan_id", "image_slot_id")
        ):
            return candidate
    return None


class BodyImage(NamedTuple):
    source_type: str
    position: str
    asset: dict[str, Any] | None


def body_images(replacements: list[dict], states: list[dict]) -> Iterator[BodyImage]:
    """Keep a missing selection visible to delivery checks, but never reuse it."""
    for item in replacements:
        if item["asset_role"] == "body_image":
            yield BodyImage("controlled_source_image", item["block_id"], item)
    for state in states:
        if is_adopted(state):
            yield BodyImage("accepted_body_image", state["image_slot_id"], adopted_candidate(state))
