"""One read-only decision for HTTP and host clients. Never authorizes a write."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Handoff:
    next_action: str
    actions: tuple[str, ...]


_SAVED = {
    "publication_frozen": Handoff("ready_to_confirm", ("view_frozen_revision", "create_mock_draft", "continue_editing")),
    "mock_draft_created": Handoff("mock_draft_created", ("view_mock_draft", "continue_editing")),
    "mock_draft_failed": Handoff("human_review", ("retry_mock_draft", "continue_editing")),
    "mock_draft_unknown": Handoff("resolve_mock_unknown", ("resolve_mock_unknown",)),
    "wechat_draft_syncing": Handoff("view_draft_operation", ("view_draft_operation",)),
    "wechat_draft_created": Handoff("view_wechat_draft", ("view_wechat_draft", "continue_editing")),
    "wechat_draft_failed": Handoff("view_draft_error", ("view_draft_error", "continue_editing")),
    "wechat_draft_unknown": Handoff("verify_wechat_backend", ("verify_wechat_backend",)),
}


def task_handoff(task: dict, *, reviewable: bool, planning_allowed: bool) -> Handoff:
    # Only a persisted plan grants a review link. Historical status strings alone do not.
    status = task.get("status")
    if not reviewable:
        action = "submit_host_brief" if planning_allowed else "fix_source"
        return Handoff("generate_editorial_brief" if planning_allowed else "fix_source",
                       (action,) if status in {"created", "analyzing", "failed"} else ())
    if status in _SAVED:
        return _SAVED[status]
    if task.get("selected_plan_id"):
        return Handoff("human_review", ("view_plans", "change_selection", "view_publication_readiness"))
    return Handoff("human_review", ("view_plans", "select_plan"))
