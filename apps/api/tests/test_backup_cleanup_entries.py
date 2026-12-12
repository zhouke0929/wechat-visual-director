"""The CLI and local settings both require a confirmed, unchanged backup preview."""
import json
import re

import pytest

from test_backup_catalog import CATALOG, LOCAL, _read, _snapshot, isolated_app, workbench  # noqa: F401
from visual_director import cli
from visual_director.data_recovery import DATASET_DATABASE
from visual_director.upgrade_data import backup_upgrade_data, capture_upgrade_data


PREVIEW = CATALOG + "/preview"
CLEANUP = CATALOG + "/cleanup"
TOKEN = "a" * 64


def _pair(client, tmp_path):
    response = client.post("/api/v1/article-tasks", files={
        "markdown_file": ("note.md", "# 私有样稿\n\n原来正文".encode(), "text/markdown"),
    })
    assert response.is_success
    for _ in range(2):
        backup_upgrade_data(capture_upgrade_data(tmp_path))
    report = _read(client, PREVIEW)
    assert report["duplicate_count"] == 1 and re.fullmatch("[a-f0-9]{64}", report["cleanup_token"])
    return report


def _offline_cli(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("VISUAL_DIRECTOR_DB", str(tmp_path / "data" / DATASET_DATABASE))
    for entry in ("_ensure_services", "_probe_json", "_request_json", "recover_dataset", "_runtime_home"):
        monkeypatch.setattr(cli, entry, lambda *a, **kw: pytest.fail("expected offline backup command"))

    def run(*args, expected=0):
        capsys.readouterr()
        code = cli.run(["data", *args, "--json"])
        output = capsys.readouterr()
        assert code == expected and not output.err
        assert all(value not in output.out for value in (tmp_path.name, "原来正文", "私有样稿"))
        body = json.loads(output.out)
        assert body["ok"] is (expected == 0)
        return body
    return run


def _error(response, status, code):
    assert response.status_code == status
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["error"]["code"] == code
    assert TOKEN not in response.text


def test_api_cleanup_uses_only_preview_and_rejects_replay(tmp_path, workbench):
    with workbench(tmp_path) as client:
        preview = _pair(client, tmp_path)
        headers = {**LOCAL, "Origin": "http://127.0.0.1:8000", "Host": "127.0.0.1:8000"}
        request = {"preview_token": preview["cleanup_token"], "confirm": True}
        response = client.post(CLEANUP, headers=headers, json=request)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert tmp_path.name not in response.text and "原来正文" not in response.text
        result = response.json()
        assert result["status"] == "complete" and result["removed_count"] == 1
        assert result["removed_bytes"] == preview["reclaimable_bytes"]
        assert _read(client, PREVIEW)["verified_count"] == 1
        _error(client.post(CLEANUP, headers=headers, json=request), 409, "backup_cleanup_stale")


def test_cli_cleanup_rechecks_before_acting_and_keeps_last_copy(tmp_path, workbench, monkeypatch, capsys):
    with workbench(tmp_path) as client:
        _pair(client, tmp_path)
    run = _offline_cli(monkeypatch, tmp_path, capsys)
    first = run("backups")
    backup_upgrade_data(capture_upgrade_data(tmp_path))
    changed = run("cleanup-backups", "--preview-token", first["cleanup_token"], "--yes", expected=5)
    assert changed["error"]["code"] == "backup_cleanup_stale" and not changed["error"]["retryable"]
    fresh = run("backups")
    assert fresh["duplicate_count"] == 2
    result = run("cleanup-backups", "--preview-token", fresh["cleanup_token"], "--yes")
    assert result["removed_count"] == 2 and result["removed_bytes"] == fresh["reclaimable_bytes"]
    assert run("backups")["verified_count"] == 1


@pytest.mark.parametrize("remote", [True, False])
def test_cleanup_requires_local_client_intent_and_browser_origin(tmp_path, workbench, remote):
    with workbench(tmp_path, remote=remote) as client:
        requests = [LOCAL] if remote else [
            {}, {**LOCAL, "Origin": "https://example.com"}, {**LOCAL, "Origin": "null"},
            {**LOCAL, "Origin": "http://127.0.0.1:9000", "Host": "127.0.0.1:8000"},
            {**LOCAL, "Origin": "http://[missing"}, {**LOCAL, "Host": "example.com"},
            [("X-Settings-Intent", "local-operator"), ("X-Settings-Intent", "read-only")],
        ]
        for headers in requests:
            result = client.post(CLEANUP, headers=headers, json={"preview_token": TOKEN, "confirm": True})
            _error(result, 403, "local_settings_required")


def test_api_requires_unambiguous_json_confirmation(tmp_path, workbench):
    with workbench(tmp_path) as client:
        before = _snapshot(tmp_path)
        for body in [
            {}, ["confirm"], {"preview_token": TOKEN}, {"confirm": True},
            {"preview_token": TOKEN, "confirm": False}, {"preview_token": TOKEN, "confirm": 1},
            {"preview_token": TOKEN, "confirm": "true"}, {"preview_token": TOKEN, "confirm": True, "path": "."},
            {"preview_token": TOKEN.upper(), "confirm": True}, {"preview_token": TOKEN[:-1], "confirm": True},
            {"preview_token": 100, "confirm": True},
        ]:
            _error(client.post(CLEANUP, headers=LOCAL, json=body), 422, "backup_cleanup_confirmation_required")
        duplicate = '{"preview_token":"' + TOKEN + '","confirm":false,"confirm":true}'
        for content, mime in [("{", "application/json"), (duplicate, "application/json"),
                              (json.dumps({"preview_token": TOKEN, "confirm": True}), "text/plain")]:
            result = client.post(CLEANUP, headers={**LOCAL, "Content-Type": mime}, content=content)
            _error(result, 422, "backup_cleanup_confirmation_required")
        extra = client.post(CLEANUP + "?path=.", headers=LOCAL, json={"preview_token": TOKEN, "confirm": True})
        _error(extra, 422, "backup_cleanup_confirmation_required")
        assert _snapshot(tmp_path) == before


def test_cli_requires_explicit_confirmation_and_no_path_override(tmp_path, isolated_app, monkeypatch, capsys):
    run = _offline_cli(monkeypatch, tmp_path, capsys)
    before = _snapshot(tmp_path)
    for args in [[], ["--yes"], ["--preview-token", TOKEN], ["--yes", "--preview-token", TOKEN.upper()],
                 ["--yes", "--preview-token", TOKEN, "--preview-token", TOKEN]]:
        error = run("cleanup-backups", *args, expected=2)
        assert error["error"]["code"] == "backup_cleanup_confirmation_required"
    for extra in [["--y"], ["--yes", "--path", str(tmp_path)]]:
        with pytest.raises(SystemExit) as exc:
            cli.run(["data", "cleanup-backups", "--preview-token", TOKEN, *extra])
        assert exc.value.code == 2
    monkeypatch.setenv("VISUAL_DIRECTOR_DATA_ROOT", str(tmp_path / "different"))
    conflict = run("cleanup-backups", "--yes", "--preview-token", TOKEN, expected=2)
    assert conflict["error"]["code"] == "backup_data_root_conflict"
    assert _snapshot(tmp_path) == before


def test_partial_cleanup_returns_actual_counts_without_retry(tmp_path, workbench, monkeypatch, capsys):
    from visual_director import backup_cleanup

    calls = []
    partial = {"status": "partial", "removed_count": 1, "removed_bytes": 100, "remaining_count": 2,
               "message": "已停止，请重新核对。"}

    def stopped(identity, *, preview_token, confirm):
        assert preview_token == TOKEN and confirm is True
        calls.append(identity["data_root"])
        return partial.copy()

    monkeypatch.setattr(backup_cleanup, "cleanup_backups", stopped)
    with workbench(tmp_path) as client:
        response = client.post(CLEANUP, headers=LOCAL, json={"preview_token": TOKEN, "confirm": True})
        assert response.status_code == 200 and response.json() == partial
    run = _offline_cli(monkeypatch, tmp_path, capsys)
    report = run("cleanup-backups", "--preview-token", TOKEN, "--yes", expected=5)
    assert report.items() >= partial.items()
    assert report["error"]["code"] == "backup_cleanup_partial" and not report["error"]["retryable"]
    assert calls == [str(tmp_path / "data")] * 2
