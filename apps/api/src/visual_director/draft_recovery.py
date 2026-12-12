"""Own a single draft attempt across processes, without holding SQLite during I/O."""
from __future__ import annotations

import hashlib
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .repository import NotFoundError, Repository, VersionConflictError
from .wechat_publisher import WechatDraftPublisher, WechatPublishResult


@contextmanager
def _attempt_lock(repository: Repository, task_id: str) -> Iterator[bool]:
    # Closing the handle (including on process death) releases ownership.
    # Do not unlink: another open handle must always refer to the same inode.
    db = Path(repository.database_path).resolve()
    directory = db.parent / ".draft-locks"
    directory.mkdir(exist_ok=True)
    key = hashlib.sha256(f"{db.name.casefold()}:{task_id}".encode()).hexdigest()
    with (directory / key).open("a+b") as handle:
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
        else:
            yield True


def _unknown() -> WechatPublishResult:
    return WechatPublishResult("unknown", None, {
        "code": "wechat_draft_result_unknown", "retryable": False,
        "message": "草稿同步中断，无法确定是否已创建。请先到公众号后台核对，不要重复发送。",
    })


def _interrupted_result(operation: dict[str, Any]) -> WechatPublishResult:
    step = next((s for s in operation["steps"] if s["step_key"] == "create_draft"), {})
    checkpoint = step.get("output")
    # A legacy running row, or a checkpoint from a previous attempt, cannot
    # establish that draft/add was never sent.
    if (step.get("status") != "running" or not isinstance(checkpoint, dict)
            or checkpoint.get("operation_version") != operation["version"]):
        return _unknown()
    if checkpoint.get("phase") == "prepared":
        return WechatPublishResult("failed", None, {
            "code": "wechat_draft_interrupted_before_send", "retryable": True,
            "message": "同步在发出创建草稿请求前中断，尚未创建，可以手动重试。",
        })
    media_id = checkpoint.get("media_id")
    if checkpoint.get("phase") == "received" and isinstance(media_id, str) and media_id.strip():
        return WechatPublishResult("succeeded", media_id, None)
    return _unknown()


def recover_interrupted_drafts(repository: Repository) -> None:
    """Reconcile only abandoned attempts; this path has no publisher or network."""
    for task_id, operation_id in repository.running_wechat_drafts():
        with _attempt_lock(repository, task_id) as acquired:
            if not acquired:
                continue
            try:
                operation = repository.get_draft_operation(operation_id)
                if operation["status"] != "running":
                    continue
                task = repository.get_task(task_id)
                result = _interrupted_result(operation)
                repository.finish_wechat_draft_operation(
                    operation_id=operation_id, expected_operation_version=operation["version"],
                    expected_task_version=task["version"], status=result.status,
                    media_id=result.media_id, error=result.error, recovered=True,
                )
            except (NotFoundError, VersionConflictError):
                # A concurrent transition won the CAS. Never force a stale result.
                continue


def run_wechat_draft(
    repository: Repository, publisher: WechatDraftPublisher, *, task_id: str,
    scope: str, idempotency_key: str, request_hash: str,
    begin: Callable[[], tuple[dict, dict, bool]],
) -> tuple[dict, dict, bool]:
    # Own the task before the running record becomes visible to another server.
    with _attempt_lock(repository, task_id) as acquired:
        if not acquired:
            replay = repository.get_idempotent_resource(
                scope=scope, idempotency_key=idempotency_key, request_hash=request_hash,
            )
            if replay:
                return repository.get_draft_operation(replay[1]), repository.get_task(task_id), True
            raise VersionConflictError("草稿同步正在进行，请稍后刷新查看结果")
        operation, task, replayed = begin()
        if replayed:
            return operation, task, True

        sending = False

        def before_create() -> None:
            nonlocal sending
            repository.checkpoint_wechat_draft(operation["id"], operation["version"])
            sending = True

        try:
            revision = repository.get_publication_revision(operation["revision_id"])
            assets = repository.list_publication_assets(revision["id"])
            if isinstance(publisher, WechatDraftPublisher):
                result = publisher.publish(revision, assets, repository.get_publication_asset,
                                           before_create=before_create)
            else:
                # Legacy three-argument adapters have no send hook. Only local
                # bundle validation is provably before the remote side effect.
                for asset in assets:
                    repository.get_publication_asset(asset["id"])
                before_create()
                result = publisher.publish(revision, assets, repository.get_publication_asset)
        except Exception:
            result = _unknown() if sending else WechatPublishResult("failed", None, {
                "code": "delivery_bundle_invalid", "retryable": True,
                "message": "发送前无法准备交付包，请检查冻结稿和图片后重试。",
            })
        if result.status == "succeeded":
            if isinstance(result.media_id, str) and result.media_id.strip():
                repository.checkpoint_wechat_draft(operation["id"], operation["version"], media_id=result.media_id)
            else:
                result = _unknown()
        finished, updated_task = repository.finish_wechat_draft_operation(
            operation_id=operation["id"], expected_operation_version=operation["version"],
            expected_task_version=task["version"], status=result.status,
            media_id=result.media_id, error=result.error,
        )
        return finished, updated_task, False
