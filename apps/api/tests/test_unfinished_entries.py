"""Exercise the two local entry points against disposable workbenches."""
import json
import threading
import time

import pytest
import uvicorn

from test_backup_catalog import LOCAL, isolated_app, workbench  # noqa: F401
from visual_director import cli
from visual_director.data_recovery import DATASET_DATABASE


BASE = "/api/v1/settings/unfinished"
PREVIEW = BASE + "/preview"
CLEANUP = BASE + "/cleanup"
TASKS = "/api/v1/article-tasks"
TOKEN = "a" * 64
REQUEST = {"preview_token": TOKEN, "confirm": True, "task_ids": ["one"]}


def _seed(client, monkeypatch):
    with monkeypatch.context() as past:
        past.setattr("visual_director.repository.utc_now", lambda: "2020-01-01T00:00:00+00:00")
        for title in ["旧稿甲", "旧稿乙"]:
            response = client.post(TASKS, files={
                "markdown_file": ("note.md", f"# {title}\n\n不应回显的正文".encode(), "text/markdown"),
            })
            assert response.is_success


def _error(response, status, code):
    assert response.status_code == status
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["error"]["code"] == code
    assert TOKEN not in response.text


@pytest.mark.parametrize("remote", [True, False])
def test_only_workbench_and_local_operator_can_see_or_change_unfinished(tmp_path, workbench, remote):
    with workbench(tmp_path, remote=remote) as client:
        requests = [LOCAL] if remote else [
            {}, {**LOCAL, "Origin": "https://example.com"}, {**LOCAL, "Host": "example.com"},
            {**LOCAL, "Origin": "http://127.0.0.1:9000", "Host": "127.0.0.1:8000"},
            [("X-Settings-Intent", "local-operator"), ("X-Settings-Intent", "read-only")],
        ]
        for headers in requests:
            _error(client.get(PREVIEW, headers=headers), 403, "local_settings_required")
            _error(client.post(CLEANUP, headers=headers, json=REQUEST), 403, "local_settings_required")


def test_api_rejects_ambiguous_or_expanded_selection(tmp_path, workbench, monkeypatch):
    with workbench(tmp_path) as client:
        _seed(client, monkeypatch)
        report = client.get(PREVIEW, headers=LOCAL).json()
        task_id = report["items"][0]["task_id"]
        payload = {**REQUEST, "preview_token": report["cleanup_token"], "task_ids": [task_id]}
        bad = "unfinished_confirmation_required"
        for field in ({"confirm": 1}, {"confirm": "true"}, {"preview_token": TOKEN.upper()}, {"path": "."},
                      *({"task_ids": ids} for ids in [None, task_id, [], [""], [1], [task_id, task_id],
                                                      [str(i) for i in range(101)]])):
            _error(client.post(CLEANUP, headers=LOCAL, json={**payload, **field}), 422, bad)
        for content, mime in [('{"confirm":false,' + json.dumps(payload)[1:], "application/json"),
                              ('{"task_ids":[],' + json.dumps(payload)[1:], "application/json"),
                              (json.dumps(payload), "text/plain"), ("{", "application/json")]:
            _error(client.post(CLEANUP, headers={**LOCAL, "Content-Type": mime}, content=content), 422, bad)
        _error(client.post(CLEANUP + "?other=1", headers=LOCAL, json=payload), 422, bad)
        wrong = {**LOCAL, "X-Settings-Runtime": "wrong"}
        _error(client.get(PREVIEW, headers=wrong), 409, "core_runtime_mismatch")
        _error(client.post(CLEANUP, headers=wrong, json=payload), 409, "core_runtime_mismatch")
        assert client.get(PREVIEW, headers=LOCAL).json() == report


def _run(capsys, *args, expected=0):
    capsys.readouterr()
    code = cli.run(["data", *args, "--json"])
    output = capsys.readouterr()
    assert code == expected and not output.err, output
    assert "不应回显的正文" not in output.out
    payload = json.loads(output.out)
    assert payload["ok"] is (expected == 0)
    return payload


def test_cli_rejects_unconfirmed_cleanup_before_contacting_service(capsys, isolated_app, monkeypatch):
    monkeypatch.setattr(cli, "_request_json", lambda *a, **kw: pytest.fail("unexpected request"))
    options = ["--task-id", "one", "--preview-token", TOKEN]
    for args in [options, ["--yes"], [*options, "--yes", "--task-id", "one"],
                 [*options, "--yes", "--preview-token", TOKEN], [*options[2:], "--yes"]]:
        result = _run(capsys, "cleanup-unfinished", *args, expected=2)
        assert result["error"]["code"] == "unfinished_confirmation_required"
    for option in [["--y"], ["--api-base", "http://localhost:9000/api/v1"]]:
        with pytest.raises(SystemExit):
            cli.run(["data", "cleanup-unfinished", *options, *option])
    for base in ["http://example.com/api/v1", "http://127.0.0.1:65536/api/v1", "http://localhost@other/api/v1"]:
        monkeypatch.setenv("VISUAL_DIRECTOR_API_BASE", base)
        assert _run(capsys, "unfinished", expected=2)["error"]["code"] == "local_settings_required"


def test_cli_and_browser_share_a_live_preview_and_reject_a_different_database(
    tmp_path, workbench, monkeypatch, capsys,
):
    with workbench(tmp_path) as client:
        _seed(client, monkeypatch)
        # TestClient already manages the app lifespan. Use the same process for
        # the CLI's real loopback HTTP requests, with proxies explicitly bypassed.
        server = uvicorn.Server(uvicorn.Config(client.app, host="127.0.0.1", port=0,
                                              log_level="warning", lifespan="off"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                assert thread.is_alive() and time.monotonic() < deadline
                time.sleep(0.05)
            port = server.servers[0].sockets[0].getsockname()[1]
            monkeypatch.setenv("VISUAL_DIRECTOR_API_BASE", f"http://127.0.0.1:{port}/api/v1")
            monkeypatch.setenv("VISUAL_DIRECTOR_DB", str(tmp_path / "data" / DATASET_DATABASE))
            monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
            monkeypatch.setenv("no_proxy", "")
            report = _run(capsys, "unfinished")
            preview = client.get(PREVIEW, headers=LOCAL)
            assert preview.headers["cache-control"] == "no-store"
            assert report == {"ok": True, **preview.json()}
            first, second = (item["task_id"] for item in report["items"])
            args = ["cleanup-unfinished", "--task-id", first, "--preview-token", report["cleanup_token"], "--yes"]
            with monkeypatch.context() as foreign:
                wrong_db = tmp_path / "other.db"
                foreign.setenv("VISUAL_DIRECTOR_DB", str(wrong_db))
                assert _run(capsys, *args, expected=3)["error"]["code"] == "core_runtime_mismatch"
                assert not wrong_db.exists()
            assert _run(capsys, *args)["removed_count"] == 1
            assert _run(capsys, *args, expected=5)["error"]["code"] == "unfinished_preview_changed"
            remaining = _run(capsys, "unfinished")
            assert [i["task_id"] for i in remaining["items"]] == [second]
            assert client.get(f"{TASKS}/{second}/editorial-brief/context").is_success
            stale = {**REQUEST, "preview_token": remaining["cleanup_token"], "task_ids": [second]}
            _error(client.post(CLEANUP, headers=LOCAL, json=stale), 409, "unfinished_preview_changed")
            assert _run(capsys, "unfinished")["protected_count"] == 1
        finally:
            server.should_exit = True
            thread.join(timeout=5)


def test_offline_does_not_start_or_create_a_fallback_database(tmp_path, isolated_app, monkeypatch, capsys):
    db = tmp_path / "missing.db"
    monkeypatch.setenv("VISUAL_DIRECTOR_DB", str(db))
    monkeypatch.setattr(cli, "_ensure_services", lambda *a, **kw: pytest.fail("unexpected startup"))
    calls = []

    def offline(method, url, **kw):
        calls.append((method, url, kw["local_only"]))
        raise ConnectionRefusedError()

    monkeypatch.setattr(cli, "_request_json", offline)
    result = _run(capsys, "unfinished", expected=3)
    assert result["error"]["code"] == "service_unavailable"
    assert calls == [("GET", "http://127.0.0.1:8000/health", True)] and not db.exists()


@pytest.mark.parametrize("lost", [True, False])
def test_no_replay_after_partial_result_or_lost_receipt(capsys, isolated_app, monkeypatch, lost):
    calls = []

    def post(method, url, *, body, headers, **kw):
        calls.append((method, url, json.loads(body)))
        if lost:
            raise TimeoutError("receipt lost")
        return {"status": "partial", "removed_count": 2, "pending_asset_count": 1, "message": "仍有一个文件待清理。"}

    monkeypatch.setattr(cli, "_unfinished_service", lambda: ("http://127.0.0.1" + BASE, LOCAL))
    monkeypatch.setattr(cli, "_request_json", post)
    result = _run(capsys, "cleanup-unfinished", "--task-id", "one", "--task-id", "two",
                  "--preview-token", TOKEN, "--yes", expected=3 if lost else 5)
    assert calls == [("POST", "http://127.0.0.1" + CLEANUP, {**REQUEST, "task_ids": ["one", "two"]})]
    assert not result["error"]["retryable"]
    if lost:
        assert result["error"]["code"] == "unfinished_result_unknown"
    else:
        assert result["removed_count"] == 2 and result["pending_asset_count"] == 1
