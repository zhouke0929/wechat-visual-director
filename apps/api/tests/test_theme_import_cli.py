"""Use disposable services; no default data directory or running workbench."""
import json
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI

from test_backup_catalog import isolated_app, workbench  # noqa: F401
from visual_director import cli


ROOT = Path(__file__).resolve().parents[3]
PACK = ROOT / "skills/wechat-visual-director/assets/theme-pack-template.json"
BASE = "/api/v1/theme-packs"
INSTALL = f"{BASE}/install"
HEADERS = {"X-Local-Intent": "local-operator"}


def _pack(name):
    return {**json.loads(PACK.read_text(encoding="utf-8")), "name": name}


def _install(client, name, *, endpoint=INSTALL, headers=HEADERS, **fields):
    files = {"theme_file": ("theme.json", json.dumps(_pack(name)).encode(), "application/json")}
    return client.post(endpoint, headers=headers, files=files, data=fields)


@contextmanager
def _loopback(app):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", lifespan="off"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            assert thread.is_alive() and time.monotonic() < deadline
            time.sleep(0.05)
        port = server.servers[0].sockets[0].getsockname()[1]
        yield f"http://127.0.0.1:{port}/api/v1"
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def _cli(base, *args, expected=0):
    result = subprocess.run(
        [sys.executable, "-m", "visual_director.cli", "theme", *args, "--api-base", base, "--no-start", "--json"],
        cwd=ROOT / "apps/api/src", capture_output=True, encoding="utf-8", timeout=30,
    )
    assert result.returncode == expected, result
    payload = json.loads(result.stdout)
    assert payload["ok"] is (expected == 0)
    return payload


def test_cli_and_previous_client_share_the_same_guard_and_undo(tmp_path, workbench, monkeypatch):
    with workbench(tmp_path) as client, _loopback(client.app) as base:
        monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
        monkeypatch.setenv("no_proxy", "")
        source = tmp_path / "新主题 1.json"
        source.write_text(json.dumps(_pack("第二版")), encoding="utf-8")
        args = ["install", "--file", str(source)]
        original = _install(client, "第一版", endpoint=BASE).raise_for_status().json()
        theme_id = original["manifest"]["id"]
        assert original["outcome"] == "installed"
        assert _install(client, "第一版").json()["outcome"] == "unchanged"

        # Same ID and version, different contents. Old callers see a read-only conflict too.
        older = _install(client, "第二版", endpoint=BASE)
        assert older.status_code == 409
        error = _cli(base, *args, expected=5)["error"]
        assert error["code"] == "theme_pack_conflict" and not error["retryable"]
        assert "作者" in error["message"] and error["details"]["next_action"] == "confirm_theme_pack_conflict"
        conflict = error["details"]["conflict"]
        assert conflict == older.json()["error"]["details"]["conflict"]
        assert conflict["current"]["name"] == "第一版"
        assert conflict["incoming"]["name"] == "第二版"
        assert client.get(BASE).json()["items"] == [original["manifest"]]

        token = ["--expected-conflict", conflict["token"]]
        copy = _cli(base, *args, "--action", "save_as", *token)
        assert copy["outcome"] == "saved_as" and copy["theme_id"] != theme_id
        assert copy["installed"] and copy["gallery_url"].endswith("/" + copy["theme_id"])
        assert _cli(base, *args, "--action", "save_as", *token)["outcome"] == "unchanged"
        assert {item["id"] for item in client.get(BASE).json()["items"]} == {theme_id, copy["theme_id"]}

        replace = [*args, "--action", "replace", *token]
        source.write_text(json.dumps(_pack("第三版")), encoding="utf-8")
        assert _cli(base, *replace, expected=5)["error"]["code"] == "theme_pack_changed"
        source.write_text(json.dumps(_pack("第二版")), encoding="utf-8")
        result = _cli(base, *replace)
        assert result["theme_id"] == theme_id and result["outcome"] == "replaced"
        assert result["manifest"]["name"] == "第二版" and result["delivery_report"]["rehearsal"]["status"] == "pass"
        assert "undo_tokens" not in client.get(BASE).json()
        listed = _cli(base, "list")
        assert listed["count"] == 2 and listed["undo_tokens"] == {theme_id: result["undo_token"]}
        undo = ["undo-replace", "--theme-id", theme_id, "--expected-undo", result["undo_token"]]
        restored = _cli(base, *undo)
        assert restored["outcome"] == "restored" and restored["manifest"] == original["manifest"]
        assert restored["delivery_report"]["rehearsal"]["status"] == "pass"
        assert client.get(BASE, headers=HEADERS).json()["undo_tokens"] == {}
        assert _cli(base, *undo, expected=5)["error"]["code"] == "theme_pack_changed"
        # Even after A -> B -> A the previous replacement confirmation is stale.
        assert _cli(base, *replace, expected=5)["error"]["code"] == "theme_pack_changed"
        by_id = {item["id"]: item for item in client.get(BASE).json()["items"]}
        assert by_id == {theme_id: original["manifest"], copy["theme_id"]: copy["manifest"]}


def test_only_one_concurrent_confirmation_can_commit(tmp_path, workbench):
    with workbench(tmp_path) as client:
        original = _install(client, "原始").raise_for_status().json()["manifest"]
        confirmations = {
            name: _install(client, name).json()["error"]["details"]["conflict"]["token"] for name in ["蓝色", "红色"]
        }
        start = threading.Barrier(2)

        def submit(name):
            start.wait(timeout=5)
            return _install(client, name, action="replace", expected_conflict=confirmations[name])

        with ThreadPoolExecutor(2) as pool:
            completed, stale = sorted(pool.map(submit, confirmations), key=lambda response: response.status_code)
        assert completed.status_code == 200 and completed.json()["outcome"] == "replaced"
        assert stale.status_code == 409 and stale.json()["error"]["code"] == "theme_pack_changed"
        assert client.get(BASE).json()["items"] == [completed.json()["manifest"]]
        undo = f"{BASE}/{original['id']}/undo-replace"
        receipt = {"expected_undo": completed.json()["undo_token"]}
        assert client.post(undo, headers=HEADERS, json=receipt).json()["manifest"] == original
        assert client.post(undo, headers=HEADERS, json=receipt).status_code == 409


def test_list_never_attaches_a_new_receipt_to_an_older_snapshot(tmp_path, workbench, monkeypatch):
    with workbench(tmp_path) as client:
        original = _install(client, "第一版").json()["manifest"]
        token = _install(client, "第二版").json()["error"]["details"]["conflict"]["token"]
        latest = _install(client, "第二版", action="replace", expected_conflict=token).json()
        assert client.get(BASE, headers=HEADERS).json()["undo_tokens"] == {original["id"]: latest["undo_token"]}
        # An installation could finish after the list snapshot but before token lookup.
        monkeypatch.setattr("visual_director.main.installed_theme_packs", lambda: [original])
        stale = client.get(BASE, headers=HEADERS).json()
        assert stale["items"] == [original] and stale["undo_tokens"] == {}


def test_old_delete_confirmation_cannot_remove_a_replacement_or_restore(tmp_path, workbench):
    from visual_director.theme_packs import theme_pack_revision

    with workbench(tmp_path) as client:
        first = _install(client, "原版").json()["manifest"]
        theme_id = first["id"]
        endpoint = f"{BASE}/{theme_id}"
        first_revision = theme_pack_revision(theme_id, expected_manifest=first)
        assert first_revision
        token = _install(client, "新版").json()["error"]["details"]["conflict"]["token"]
        second = _install(client, "新版", action="replace", expected_conflict=token).json()
        second_revision = theme_pack_revision(theme_id, expected_manifest=second["manifest"])
        assert second_revision and second_revision != first_revision

        def remove(revision):
            return client.delete(endpoint, headers=HEADERS, params={"expected_revision": revision})

        stale = remove(first_revision)
        assert stale.status_code == 409 and stale.json()["error"]["code"] == "theme_pack_changed"
        assert client.get(BASE).json()["items"] == [second["manifest"]]
        restored = client.post(f"{endpoint}/undo-replace", headers=HEADERS, json={"expected_undo": second["undo_token"]})
        assert restored.json()["manifest"] == first
        assert remove(first_revision).status_code == remove(second_revision).status_code == 409
        latest = theme_pack_revision(theme_id, expected_manifest=first)
        assert latest and remove(latest).json() == {"deleted": True, "theme_id": theme_id}
        assert remove(latest).status_code == 409
        assert not client.get(BASE).json()["items"]


def test_legacy_delete_still_works_but_malformed_confirmations_do_not(tmp_path, workbench):
    from visual_director.theme_packs import theme_pack_revision

    with workbench(tmp_path) as client:
        first = _install(client, "原版").json()["manifest"]
        endpoint = f"{BASE}/{first['id']}"
        revision = theme_pack_revision(first["id"])
        assert revision
        assert client.delete(endpoint, params={"expected_revision": revision}).status_code == 403
        for params in [{"expected_revision": ["a" * 64, revision]}, {"revision": revision}]:
            assert client.delete(endpoint, headers=HEADERS, params=params).status_code == 422
        assert client.request("DELETE", endpoint, headers=HEADERS, json={"expected_revision": revision}).status_code == 422
        assert client.get(BASE).json()["items"] == [first]
        assert client.delete(endpoint, headers=HEADERS).status_code == 200
        assert client.delete(endpoint, headers=HEADERS).status_code == 404


@pytest.mark.parametrize("remote", [True, False])
def test_theme_writes_require_local_operator(tmp_path, workbench, remote):
    with workbench(tmp_path, remote=remote) as client:
        cases = [HEADERS] if remote else [
            {}, {**HEADERS, "Origin": "https://example.com"},
            [("X-Local-Intent", "local-operator"), ("X-Local-Intent", "other")],
        ]
        for headers in cases:
            assert "undo_tokens" not in client.get(BASE, headers=headers).json()
            for endpoint in [INSTALL, BASE]:
                assert _install(client, "第一版", endpoint=endpoint, headers=headers).status_code == 403
            assert client.delete(f"{BASE}/custom_theme", headers=headers).status_code == 403
            undo = client.post(f"{BASE}/custom_theme/undo-replace", headers=headers, json={"expected_undo": "a" * 64})
            assert undo.status_code == 403
        assert not client.get(BASE).json()["items"]


def test_cli_never_uses_legacy_write_route_even_for_unqualified_install(isolated_app):
    legacy = FastAPI()
    writes = []

    @legacy.post(BASE)
    def unsafe_install():
        writes.append(True)
        return {"installed": True}

    @legacy.get("/{path:path}")
    def fallback(path: str):
        return {}

    with _loopback(legacy) as base:
        for args in [[], ["--action", "replace", "--expected-conflict", "a" * 64]]:
            result = _cli(base, "install", "--file", str(PACK), *args, expected=3)
            assert result["error"]["code"] == "theme_pack_upgrade_required"
        assert not writes


def test_ambiguous_confirmation_and_stale_undo_are_rejected(tmp_path, workbench):
    with workbench(tmp_path) as client:
        initial = _install(client, "第一版").json()["manifest"]
        first = _install(client, "第二版").json()["error"]["details"]["conflict"]["token"]
        for bad in [{"action": ["save_as", "replace"], "expected_conflict": first},
                    {"action": "replace", "expected_conflict": ["a" * 64, first]}]:
            assert _install(client, "第二版", **bad).status_code == 422
        assert client.get(BASE).json()["items"] == [initial]
        second = _install(client, "第二版", action="replace", expected_conflict=first).json()
        undo = f"{BASE}/{initial['id']}/undo-replace"
        token = second["undo_token"]
        ambiguous = '{"expected_undo":"","expected_undo":"' + token + '"}'
        assert client.post(undo, headers={**HEADERS, "Content-Type": "application/json"},
                           content=ambiguous).status_code == 422
        assert client.post(undo, headers=HEADERS, json={"expected_undo": token, "confirm": False}).status_code == 422
        third = _install(client, "第三版").json()["error"]["details"]["conflict"]["token"]
        latest = _install(client, "第三版", action="replace", expected_conflict=third).json()
        assert client.post(undo, headers=HEADERS, json={"expected_undo": token}).status_code == 409
        assert client.get(BASE).json()["items"] == [latest["manifest"]]
        restored = client.post(undo, headers=HEADERS, json={"expected_undo": latest["undo_token"]})
        assert restored.json()["manifest"] == second["manifest"]


def test_cli_requires_one_explicit_choice_before_posting(monkeypatch, capsys, isolated_app):
    monkeypatch.setattr(cli, "_request_json", lambda *a, **kw: pytest.fail("unexpected request"))
    token = ["--expected-conflict", "a" * 64]
    replace = ["--action", "replace"]
    for fields in [token, replace, [*replace, *token, *token], [*replace, *token, "--action", "save_as"]]:
        code = cli.run(["theme", "install", "--no-start", "--json", "--file", str(PACK), *fields])
        assert code == 2
        assert json.loads(capsys.readouterr().out)["error"]["code"] == "theme_pack_confirmation_required"
    for theme in ["../other", "bad/id", ""]:
        code = cli.run(["theme", "undo-replace", "--no-start", "--json", "--theme-id", theme,
                        "--expected-undo", "b" * 64])
        assert code == 2
        assert json.loads(capsys.readouterr().out)["error"]["code"] == "theme_pack_confirmation_required"


def test_cli_does_not_replay_a_write_if_receipt_is_lost(monkeypatch, capsys, isolated_app):
    calls = []

    def disconnect(method, url, **kwargs):
        calls.append((method, url))
        raise ConnectionResetError()

    monkeypatch.setattr(cli, "_request_json", disconnect)
    code = cli.run(["theme", "install", "--no-start", "--json", "--file", str(PACK),
                    "--action", "replace", "--expected-conflict", "d" * 64])
    error = json.loads(capsys.readouterr().out)["error"]
    assert code == 3 and error["code"] == "theme_pack_result_unknown" and not error["retryable"]
    assert calls == [("POST", f"{cli.DEFAULT_API_BASE}/theme-packs/install")]


@pytest.mark.parametrize("outcome", ["saved_as", "replaced"])
def test_cli_does_not_claim_replace_on_a_mismatched_or_incomplete_receipt(monkeypatch, capsys, isolated_app, outcome):
    receipt = {"manifest": _pack("新版"), "outcome": outcome, "installed": True}
    monkeypatch.setattr(cli, "_request_json", lambda *a, **kw: receipt)
    code = cli.run(["theme", "install", "--no-start", "--json", "--file", str(PACK),
                    "--action", "replace", "--expected-conflict", "d" * 64])
    error = json.loads(capsys.readouterr().out)["error"]
    assert code != 0 and error["code"] == "theme_pack_result_invalid" and not error["retryable"]
