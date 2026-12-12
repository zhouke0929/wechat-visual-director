"""Exercise the local backup APIs against isolated installs, never the user's profile."""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from test_data_recovery import make_dataset
from visual_director.data_recovery import DATASET_DATABASE
from visual_director.image_provider import ManualImageProvider


CATALOG = "/api/v1/settings/backups"
LOCAL = {"X-Settings-Intent": "local-operator"}
UPGRADE = "data-before-upgrade-00000000000040008000000000000001"
RECOVERY = "data-before-recovery-20261213T031522000123Z"


@pytest.fixture
def isolated_app(tmp_path, monkeypatch):
    # main creates an app at import time too. Keep both apps off the default database.
    for name in tuple(os.environ):
        if name == "VISUAL_DIRECTOR_WEB_DIST":
            monkeypatch.setenv(name, str(Path(os.environ[name]).resolve()))
        elif name.startswith(("VISUAL_DIRECTOR_", "IMAGE_API_", "AGNES_", "GEMINI_", "WECHAT_")):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VISUAL_DIRECTOR_DB", ":memory:")
    monkeypatch.setenv("VISUAL_DIRECTOR_ENV_FILE", str(tmp_path / "config/.env.local"))
    monkeypatch.setenv("VISUAL_DIRECTOR_THEME_PACK_DIR", str(tmp_path / "data/theme-packs"))
    from visual_director.main import create_app
    return create_app


@pytest.fixture
def workbench(isolated_app, monkeypatch):
    @contextmanager
    def start(owner, install=None, *, remote=False):
        if install is not None:
            monkeypatch.setenv("VISUAL_DIRECTOR_INSTALL_ROOT", str(install))
        app = isolated_app(str(owner / "data" / DATASET_DATABASE), image_provider=ManualImageProvider())
        if remote:
            @app.middleware("http")
            async def remote_client(request, call_next):
                request.scope["client"] = ("192.0.2.1", 12345)
                return await call_next(request)

        with closing(app.state.repository.connection), TestClient(app) as client:
            yield client

    return start


def _verification(backup_id):
    return f"{CATALOG}/{backup_id}/verification"


def _read(client, endpoint=CATALOG):
    response = client.get(endpoint, headers=LOCAL)
    assert response.status_code == 200, response.text
    assert "no-store" in response.headers["cache-control"]
    assert "private-" not in response.text and "原来正文" not in response.text
    return response.json()


def _snapshot(root):
    return {
        path.relative_to(root): (path.stat().st_mtime_ns, path.read_bytes()) if path.is_file() else None
        for path in root.rglob("*")
    }


def _bytes(root):
    return sum(p.stat().st_size for p in root.rglob("*") if p.is_file())


def test_shared_history_includes_legacy_install_backups_and_separates_host_changes(tmp_path, workbench):
    owner, install = tmp_path / "共享 #1", tmp_path / "program"
    upgrade = owner / "backups" / UPGRADE
    recovery = install / "backups" / RECOVERY
    make_dataset(upgrade, ["private-new", "private-other"])
    make_dataset(recovery, ["private-old"])
    theme = upgrade / "theme-packs/custom/private-theme.json"
    theme.parent.mkdir(parents=True)
    theme.write_bytes(b"{}")
    host = install / "backups/host-skills/registration-abc123xy"
    (host / "codex").mkdir(parents=True)
    (host / "codex/private-note").write_bytes(b"private-host")
    # Unknown names, unrelated histories and incomplete staging areas must not be inventoried.
    (host.parent / "private-other").mkdir()
    (host.parent / "private-other/file").write_bytes(b"ignored")
    (owner / "backups/.backup-private-stage").mkdir()
    make_dataset(owner / "backups/data-before-upgrade-private-unknown", ["private-unknown"])
    make_dataset(tmp_path / "other/backups" / UPGRADE, ["private-foreign"])
    (install / "install.json").write_text('{"current_version":"9.9.9","previous_version":"8.8.8"}')
    with workbench(owner, install) as client:
        before = _snapshot(tmp_path)
        result = _read(client)
        assert result["partial"] is False
        assert result["total_bytes"] == _bytes(upgrade) + _bytes(recovery)
        assert [(Path(h["path"]), h["size_bytes"]) for h in result["host_skills"]] == [(host, _bytes(host))]
        items = result["items"]
        assert len(items) == 2
        by_id = {item["id"]: item for item in items}
        for key, kind, folder, count in [
            ("data--" + UPGRADE, "upgrade", upgrade, 2),
            ("install--" + RECOVERY, "recovery", recovery, 1),
        ]:
            item = by_id[key]
            assert item["kind"] == kind and Path(item["path"]) == folder
            assert item["size_bytes"] == _bytes(folder)
            assert item["source_version"] is None  # installation metadata is not a per-backup record
            if kind == "recovery":
                assert item["timestamp"] == "2026-12-13T03:15:22.000123+00:00"
            else:
                assert item["time_kind"] == "modified"  # legacy UUIDs carry no creation time
            checked = _read(client, _verification(key))
            assert checked["status"] == "verified" and checked["task_count"] == count
            assert checked["reason"] is None
        assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("installed", [True, False], ids=["same-root", "source"])
def test_only_current_roots_listed_once_and_no_empty_backup_directory_created(tmp_path, workbench, installed):
    owner = tmp_path / "app"
    make_dataset(tmp_path / "backups" / UPGRADE, ["private-not-ours"])
    with workbench(owner, owner if installed else None) as client:
        result = _read(client)
        assert result["items"] == result["host_skills"] == []
        assert result["total_bytes"] == 0 and result["partial"] is False
        assert not (owner / "backups").exists()
        backup = owner / "backups" / RECOVERY
        make_dataset(backup, ["private-task"])
        result = _read(client)
        assert [item["id"] for item in result["items"]] == ["data--" + RECOVERY]
        assert result["total_bytes"] == _bytes(backup)
        assert client.get(_verification("install--" + RECOVERY), headers=LOCAL).status_code == 404


@pytest.mark.parametrize("remote", [False, True])
def test_backup_reads_require_local_origin_client_and_intent(tmp_path, workbench, remote):
    make_dataset(tmp_path / "backups" / UPGRADE, ["private-task"])
    with workbench(tmp_path, remote=remote) as client:
        for endpoint in (CATALOG, CATALOG + "/preview", _verification("data--" + UPGRADE)):
            headers = [LOCAL] if remote else [{}, {**LOCAL, "Origin": "https://example.com"}]
            for request_headers in headers:
                denied = client.get(endpoint, headers=request_headers)
                assert denied.status_code == 403
                assert UPGRADE not in denied.text and tmp_path.name not in denied.text


def test_preview_matches_offline_cli_without_paths_or_private_data(tmp_path, workbench, monkeypatch, capsys):
    from visual_director import cli

    make_dataset(tmp_path / "backups" / UPGRADE, ["private-article"])
    make_dataset(tmp_path / "backups" / RECOVERY, ["private-article"])
    with workbench(tmp_path) as client:
        before = _snapshot(tmp_path)
        online = _read(client, CATALOG + "/preview")
        assert online["verified_count"] == 2 and online["duplicate_count"] == 1
        assert _snapshot(tmp_path) == before
    monkeypatch.setenv("VISUAL_DIRECTOR_DB", str(tmp_path / "data" / DATASET_DATABASE))
    capsys.readouterr()
    assert cli.run(["data", "backups", "--json"]) == 0
    output = capsys.readouterr().out
    assert tmp_path.name not in output and "private-" not in output
    assert json.loads(output) == {"ok": True, **online}


def test_verification_accepts_only_known_ids_and_does_not_use_request_paths(tmp_path, workbench, monkeypatch):
    owner = tmp_path / "app"
    make_dataset(owner / "backups" / UPGRADE, ["private-good"])
    make_dataset(owner / "backups" / (UPGRADE + "-copy"), ["private-other"])
    make_dataset(owner / "backups/host-skills/registration-12345678", ["private-host"])
    make_dataset(owner / RECOVERY, ["private-outside"])
    with workbench(owner) as client:
        # Listing is metadata only. Invalid lookups must never open even a readable SQLite file.
        monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: pytest.fail("opened a database"))
        assert [item["id"] for item in _read(client)["items"]] == ["data--" + UPGRADE]
        for key in (
            UPGRADE, "other--" + UPGRADE, "data--" + RECOVERY, "data--" + UPGRADE + "-copy",
            "data--..%2F" + RECOVERY, "data--..%5C" + RECOVERY, "data--" + UPGRADE + "%00",
            "data--host-skills%2Fregistration-12345678",
        ):
            response = client.get(_verification(key), headers=LOCAL)
            assert response.status_code == 404, key
            assert tmp_path.name not in response.text


def test_verification_rechecks_the_current_copy_and_never_repairs_or_deletes_it(tmp_path, workbench):
    root = tmp_path / "backups" / UPGRADE
    make_dataset(root, ["private-task"])
    database = root / DATASET_DATABASE
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE tasks SET title='private-title', markdown='private-copy'")
        db.execute("CREATE TABLE image_candidates(output_filename TEXT, output_sha256 TEXT)")
    endpoint = _verification("data--" + UPGRADE)
    with workbench(tmp_path) as client:
        assert _read(client, endpoint)["status"] == "verified"
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("INSERT INTO image_candidates VALUES ('private-missing.png', 'private-digest')")
        before = _snapshot(tmp_path)
        result = _read(client, endpoint)
        assert result["status"] == "incomplete" and result["task_count"] == 1 and result["reason"]
        assert _snapshot(tmp_path) == before
        database.write_bytes(b"private-corrupt")
        before = _snapshot(tmp_path)
        result = _read(client, endpoint)
        assert result["status"] == "unavailable" and result["task_count"] is None and result["reason"]
        assert _read(client)["total_bytes"] == _bytes(root)
        assert _snapshot(tmp_path) == before


def _link_directory(link: Path, target: Path):
    # Ordinary Windows users can create directory junctions without symlink privileges.
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.mark.parametrize("redirect", ["root", "entry", "asset"])
def test_redirect_after_listing_never_verifies_or_counts_external_files(
    tmp_path, workbench, monkeypatch, redirect,
):
    owner = tmp_path / "app"
    backup = owner / "backups" / UPGRADE
    make_dataset(backup, ["private-original"])
    key = "data--" + UPGRADE
    with workbench(owner) as client:
        assert [item["id"] for item in _read(client)["items"]] == [key]
        link = {"root": backup.parent, "entry": backup, "asset": backup / "image-assets"}[redirect]
        outside = tmp_path / "outside"
        link.rename(outside)
        _link_directory(link, outside)
        before = _snapshot(outside)
        monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: pytest.fail("opened redirected backup"))
        result = _read(client)
        assert result["partial"] is True and result["total_bytes"] == 0
        if redirect == "asset":
            assert [item["size_bytes"] for item in result["items"]] == [None]
            assert _read(client, _verification(key))["status"] == "unavailable"
        else:
            assert result["items"] == []
            assert client.get(_verification(key), headers=LOCAL).status_code == 404
        assert _snapshot(outside) == before
