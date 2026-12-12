"""Restart tests for the real draft workflow, with an isolated DB and fake transport."""
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest
from fastapi.testclient import TestClient

from test_api_workflow import _freeze_publication, _prepare_publication_ready_task
from test_delivery import _Response
from test_wechat_upload_recovery import publisher
from visual_director.main import create_app


class Transport:
    def __init__(self):
        self.mode = "success"
        self.calls = 0
        self.sent = 0
        self.entered = Event()
        self.release = Event()

    def __call__(self, request, **kwargs):
        self.calls += 1
        if "/token?" in request.full_url:
            return _Response({"access_token": "fake-token", "expires_in": 7200})
        if "/draft/add?" not in request.full_url:
            if self.mode == "before":
                raise TimeoutError("upload interrupted")
            return _Response({"media_id": "fake-image", "url": "https://example.test/image"})
        self.sent += 1
        if self.mode == "waiting":
            self.entered.set()
            assert self.release.wait(15)
        if self.mode == "after":
            raise TimeoutError("no receipt")
        if self.mode == "reject":
            return _Response({"errcode": 45009})
        return _Response({"media_id": "fake-draft"})


def start(client, frozen):
    return client.post(
        f'/api/v1/publication-revisions/{frozen["revision"]["id"]}/wechat-draft',
        headers={"Idempotency-Key": "create"},
        json={"expected_task_version": frozen["task"]["version"], "draft_slot": "primary"},
    )


def action(client, operation, task, key, path="wechat-retry", **fields):
    return client.post(
        f'/api/v1/draft-operations/{operation["id"]}/{path}',
        headers={"Idempotency-Key": key},
        json={"expected_task_version": task["version"], "expected_operation_version": operation["version"], **fields},
    )


def state(client, task_id):
    url = f"/api/v1/article-tasks/{task_id}"
    task = client.get(url).json()["task"]
    operation, = client.get(f"{url}/draft-operations").json()["items"]
    return operation, task


@pytest.mark.parametrize("retry", [False, True])
@pytest.mark.parametrize("phase,expected", [
    ("before", "failed"), ("after", "unknown"), ("receipt", "succeeded"), ("legacy", "unknown"),
])
def test_restart_recovers_without_sending(tmp_path, monkeypatch, phase, expected, retry):
    db = str(tmp_path / "draft.db")
    transport = Transport()
    app = create_app(db, wechat_publisher=publisher(tmp_path, transport))
    repo = app.state.repository
    with TestClient(app) as client:
        task, _ = _prepare_publication_ready_task(client)
        frozen = _freeze_publication(client, task)
        if retry:
            transport.mode = "reject"
            failed = start(client, frozen).json()
            assert failed["operation"]["status"] == "failed"
            # Clear transport caches so a retry can also stop in the upload stage.
            app.state.wechat_publisher = publisher(tmp_path, transport)
        transport.mode = phase
        record = repo._record_event_locked

        def interrupt_commit(task_id, event_type, payload, now):
            if event_type in {"wechat_draft_failed", "wechat_draft_unknown", "wechat_draft_succeeded"}:
                raise RuntimeError("interrupted before final commit")
            return record(task_id, event_type, payload, now)

        monkeypatch.setattr(repo, "_record_event_locked", interrupt_commit)
        with pytest.raises(RuntimeError, match="interrupted before final commit"):
            if retry:
                action(client, failed["operation"], failed["task"], "retry")
            else:
                start(client, frozen)
        before, syncing = state(client, task["id"])
        assert before["status"] == "running" and syncing["status"] == "wechat_draft_syncing"
        if phase == "legacy":
            # Old releases did not journal the send boundary or the server receipt.
            with repo.connection:
                repo.connection.execute("UPDATE draft_operation_steps SET output_json = NULL WHERE step_key = 'create_draft'")
    assert transport.sent == int(retry) + int(phase != "before")
    calls = transport.calls
    repo.connection.close()
    with TestClient(create_app(db, wechat_publisher=publisher(tmp_path, transport))) as restarted:
        op, current = state(restarted, task["id"])
        assert op["status"] == expected
        assert op["steps"][-1]["status"] == expected
        assert op["steps"][-1]["attempt_count"] == 1 + int(retry)
        assert op["version"] == before["version"] + 1
        assert current["version"] == syncing["version"] + 1
        assert current["status"] == ("wechat_draft_created" if expected == "succeeded" else f"wechat_draft_{expected}")
        assert start(restarted, frozen).json()["idempotency_replayed"]
        if retry:
            assert action(restarted, failed["operation"], failed["task"], "retry").json()["idempotency_replayed"]
        assert transport.calls == calls
        if expected == "succeeded":
            assert op["media_id"] == "fake-draft"
            assert restarted.app.state.repository.suggested_draft_slot(task["id"]) == "draft-2"
        if expected == "unknown":
            assert not op["last_error"]["retryable"]
            assert action(restarted, op, current, "must-not-send").status_code == 409
            assert restarted.post(f'/api/v1/publication-revisions/{op["revision_id"]}/continue-editing',
                                  json={"expected_task_version": current["version"]}).status_code == 409
            outcome = "confirmed_not_created" if retry else "confirmed_succeeded"
            resolved = action(restarted, op, current, "resolve", "resolve-unknown",
                              outcome=outcome, evidence="模拟人工核对公众号后台的结果。")
            assert resolved.status_code == 200, resolved.text
            op, current = state(restarted, task["id"])
            assert op["status"] == ("failed" if retry else "succeeded")
            assert transport.calls == calls
        if op["status"] == "failed":
            assert op["last_error"]["retryable"]
            assert action(restarted, op, current, "not-a-mock", "retry").status_code == 409
            transport.mode = "success"
            result = action(restarted, op, current, "manual-retry")
            assert result.status_code == 200, result.text
            assert result.json()["operation"]["media_id"] == "fake-draft"
            assert transport.sent == int(retry) + int(phase != "before") + 1
        final = state(restarted, task["id"])
    calls = transport.calls
    with TestClient(create_app(db, wechat_publisher=publisher(tmp_path, transport))) as again:
        assert state(again, task["id"]) == final
        assert transport.calls == calls


def test_active_send_survives_second_server_and_old_timestamp(tmp_path):
    transport = Transport()
    transport.mode = "waiting"
    db = str(tmp_path / "active.db")
    with TestClient(create_app(db, wechat_publisher=publisher(tmp_path, transport))) as client:
        task, _ = _prepare_publication_ready_task(client)
        frozen = _freeze_publication(client, task)
        with ThreadPoolExecutor(1) as pool:
            pending = pool.submit(start, client, frozen)
            try:
                assert transport.entered.wait(10)
                connection = client.app.state.repository.connection
                with connection:
                    connection.execute("UPDATE draft_operations SET updated_at = '2000-01-01T00:00:00+00:00'")
                with TestClient(create_app(db, wechat_publisher=publisher(tmp_path, transport))) as other:
                    op, current = state(other, task["id"])
                    assert op["status"] == "running"
                    assert current["status"] == "wechat_draft_syncing"
                    assert start(other, frozen).json()["idempotency_replayed"]
                    assert transport.sent == 1
            finally:
                transport.release.set()
            assert pending.result().json()["operation"]["status"] == "succeeded"


def test_process_exits_before_receipt_is_durable(tmp_path):
    db = str(tmp_path / "crash.db")
    transport = Transport()
    with TestClient(create_app(db, wechat_publisher=publisher(tmp_path, transport))) as client:
        task, _ = _prepare_publication_ready_task(client)
        frozen = _freeze_publication(client, task)
        child = subprocess.run(
            [sys.executable, __file__, db, frozen["revision"]["id"], str(frozen["task"]["version"])],
            env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
                 "VISUAL_DIRECTOR_DB": str(tmp_path / "module.db"),
                 "VISUAL_DIRECTOR_ENV_FILE": str(tmp_path / "unused.env")},
            timeout=40, capture_output=True,
        )
        assert child.returncode == 74, child.stderr
        assert state(client, task["id"])[0]["status"] == "running"
    with TestClient(create_app(db, wechat_publisher=publisher(tmp_path, transport))) as restarted:
        op, current = state(restarted, task["id"])
        assert op["status"] == "unknown" and current["status"] == "wechat_draft_unknown"
        assert not op["media_id"] and not op["last_error"]["retryable"]
        assert transport.calls == 0


if __name__ == "__main__":
    # A hard exit deliberately skips all finally blocks, including lock release.
    _, db, revision_id, version = sys.argv
    app = create_app(db, wechat_publisher=publisher(Path(db).parent, Transport()))
    checkpoint = app.state.repository.checkpoint_wechat_draft

    def exit_on_receipt(*args, media_id=None):
        if media_id == "fake-draft":
            os._exit(74)
        checkpoint(*args, media_id=media_id)

    app.state.repository.checkpoint_wechat_draft = exit_on_receipt
    with TestClient(app) as client:
        start(client, {"revision": {"id": revision_id}, "task": {"version": int(version)}})
