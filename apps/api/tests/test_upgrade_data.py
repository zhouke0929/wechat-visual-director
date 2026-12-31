from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

import pytest

from visual_director.data_recovery import DataRecoveryError, _read_history_candidates
from visual_director.backup_catalog import list_backups
from visual_director.version import runtime_identity
from visual_director.upgrade_data import backup_upgrade_data, capture_upgrade_data, dataset_snapshot, verify_upgrade_data
from test_data_recovery import make_dataset
from installer_fixture import copy_install_checks


REPO = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-8"])
def test_install_history_distinguishes_absent_corrupt_and_readable(tmp_path, encoding):
    history = tmp_path / "config/install-history.json"
    assert not _read_history_candidates(history)
    history.parent.mkdir()
    history.write_text(json.dumps({"data_root": str(tmp_path / "data")}), encoding=encoding)
    assert _read_history_candidates(history) == [tmp_path / "data"]
    for bad in ("{", "null", "{}", '{"installations":"invalid"}'):
        history.write_text(bad, encoding=encoding)
        with pytest.raises(DataRecoveryError) as failure:
            capture_upgrade_data(tmp_path)
        assert failure.value.code == "install_history_invalid"


def test_upgrade_includes_user_configuration_without_surfacing_values(tmp_path):
    config = tmp_path / "config/.env.local"
    config.parent.mkdir()
    config.write_text("IMAGE_API_KEY=test-only-keep-private", encoding="utf-8")
    baseline = capture_upgrade_data(tmp_path)
    assert "test-only-keep-private" not in json.dumps(baseline)
    assert verify_upgrade_data(baseline, tmp_path)["preserved"]
    config.write_text("", encoding="utf-8")
    with pytest.raises(DataRecoveryError) as failure:
        verify_upgrade_data(baseline, tmp_path)
    assert failure.value.code == "upgrade_config_changed"
    assert "test-only-keep-private" not in json.dumps(failure.value.details)


def test_shared_data_and_explicit_config_are_checked_separately(tmp_path):
    install = tmp_path / "installation"
    install.mkdir()
    data = tmp_path / "profile/data"
    config = install / "config.local"
    config.write_text("IMAGE_PROVIDER=test", encoding="utf-8")
    (install / "install.json").write_text(json.dumps({
        "data_root": str(data), "config_file": str(config),
    }), encoding="utf-8-sig")
    baseline = capture_upgrade_data(install, target_data_root=data)
    assert verify_upgrade_data(baseline, install)["preserved"]
    config.unlink()
    with pytest.raises(DataRecoveryError) as failure:
        verify_upgrade_data(baseline, install)
    assert failure.value.code == "upgrade_config_changed"


def test_upgrade_preserves_ids_and_assets_not_just_counts(tmp_path: Path) -> None:
    install = tmp_path / "installed"
    make_dataset(install / "data", ["old-task"])
    before = capture_upgrade_data(install)
    result = verify_upgrade_data(before, install)
    assert result["preserved"] is True
    assert result["before_task_count"] == result["after_task_count"] == 1
    with sqlite3.connect(install / "data/visual-director.db") as connection:
        connection.execute("UPDATE tasks SET id = 'different-task'")
    with pytest.raises(DataRecoveryError, match="不完整") as error:
        verify_upgrade_data(before, install)
    assert error.value.code == "upgrade_data_continuity_failed"
    assert error.value.details["missing_task_count"] == 1


@pytest.mark.parametrize("edit", ["article", "image_selection"])
def test_upgrade_verifies_content_and_adoption_while_allowing_new_columns(tmp_path, edit):
    install = tmp_path / "installed"
    make_dataset(install / "data", ["old-task"])
    db = install / "data/visual-director.db"
    with sqlite3.connect(db) as connection:
        connection.execute("CREATE TABLE image_slot_states (id TEXT PRIMARY KEY, selected_candidate_id TEXT)")
        connection.execute("INSERT INTO image_slot_states VALUES ('slot', 'adopted')")
    before = backup_upgrade_data(capture_upgrade_data(install))
    with sqlite3.connect(db) as connection:
        connection.execute("ALTER TABLE tasks ADD COLUMN content_edits_json TEXT DEFAULT '{}' ")
    assert verify_upgrade_data(before, install)["preserved"]
    with sqlite3.connect(db) as connection:
        connection.execute("UPDATE tasks SET markdown = '错误正文'" if edit == "article" else
                           "UPDATE image_slot_states SET selected_candidate_id = NULL")
    with pytest.raises(DataRecoveryError) as error:
        verify_upgrade_data(before, install)
    assert error.value.details["changed_record_count"] == 1


@pytest.mark.parametrize("asset", ["image-assets/image.png", "publication-assets/article.html"])
def test_missing_or_changed_assets_block_success(tmp_path: Path, asset: str) -> None:
    install = tmp_path / "installed"
    make_dataset(install / "data", ["task"])
    before = capture_upgrade_data(install)
    (install / "data" / asset).write_bytes(b"changed but same file count")
    with pytest.raises(DataRecoveryError) as error:
        verify_upgrade_data(before, install)
    assert error.value.details["changed_asset_count"] == 1
    (install / "data" / asset).unlink()
    with pytest.raises(DataRecoveryError):
        verify_upgrade_data(before, install)


def test_empty_target_with_independent_source_allows_install_without_import(tmp_path: Path) -> None:
    source = tmp_path / "source"
    install = tmp_path / "installed"
    make_dataset(source, ["old"])
    make_dataset(install / "data", [])
    before = dataset_snapshot(source)
    baseline = capture_upgrade_data(install, candidates=(source, source, install / "data"))
    assert baseline["before"]["task_count"] == 0
    assert len(baseline["migration_candidates"]) == 1
    assert baseline["migration_candidates"][0]["root"] == str(source.resolve())
    assert baseline["warnings"] == ["optional_data_migration_available"]
    report = verify_upgrade_data(baseline, install)
    assert report["preserved"] is True and report["after_task_count"] == 0
    assert report["migration_candidates"] == baseline["migration_candidates"]
    assert dataset_snapshot(source) == before
    assert dataset_snapshot(install / "data")["task_count"] == 0


@pytest.mark.parametrize("source_tasks", [[], ["old"]])
def test_foreign_runtime_is_a_service_conflict_not_required_migration(tmp_path: Path, source_tasks) -> None:
    source = tmp_path / "source"
    install = tmp_path / "installed"
    make_dataset(source, source_tasks)
    make_dataset(install / "data", ["other"])
    with pytest.raises(DataRecoveryError) as error:
        capture_upgrade_data(install, running={"root": str(source), "task_count": len(source_tasks)})
    assert error.value.code == "upgrade_runtime_conflict"
    assert error.value.details["action"] == "resolve_runtime_conflict"
    assert dataset_snapshot(install / "data")["task_ids"] == ["other"]


@pytest.mark.parametrize("with_manifest", [False, True])
def test_upgrade_or_reinstall_preserves_own_data_despite_independent_source(tmp_path, with_manifest):
    install = tmp_path / "installed"
    source = tmp_path / "developer-data"
    make_dataset(install / "data", ["own-task"])
    make_dataset(source, ["developer-task"])
    if with_manifest:
        (install / "install.json").write_text(json.dumps({"data_root": str(install / "data")}), encoding="utf-8")
    original = dataset_snapshot(install / "data")
    source_original = dataset_snapshot(source)
    baseline = backup_upgrade_data(capture_upgrade_data(install, running={"root": str(install / "data"), "task_count": 1}, candidates=(source,)))
    assert dataset_snapshot(Path(baseline["backup_root"]))["task_ids"] == ["own-task"]
    assert verify_upgrade_data(baseline, install)["preserved"] is True
    assert dataset_snapshot(install / "data") == original
    assert dataset_snapshot(source) == source_original


def test_unhealthy_optional_source_does_not_block_or_modify_fresh_install(tmp_path):
    source = tmp_path / "developer-data"
    source.mkdir()
    database = source / "visual-director.db"
    database.write_bytes(b"unrelated broken development database")
    baseline = capture_upgrade_data(tmp_path / "installed", candidates=(source,))
    assert baseline["migration_candidates"] == []
    assert database.read_bytes() == b"unrelated broken development database"


def test_genuine_first_install_with_no_history_is_allowed(tmp_path: Path) -> None:
    install = tmp_path / "installed"
    before = capture_upgrade_data(install, candidates=(tmp_path / "absent",))
    make_dataset(install / "data", [])
    assert verify_upgrade_data(before, install)["preserved"] is True


def test_changed_manifest_data_root_is_not_silently_reset(tmp_path: Path) -> None:
    install = tmp_path / "installed"
    install.mkdir()
    (install / "install.json").write_text(json.dumps({"data_root": str(tmp_path / "custom-data")}), encoding="utf-8")
    with pytest.raises(DataRecoveryError) as error:
        capture_upgrade_data(install)
    assert error.value.code == "upgrade_data_root_changed"


def test_legacy_virtual_install_prefix_keeps_its_adjacent_data(tmp_path):
    actual = tmp_path / "actual-install"
    virtual = tmp_path / "old-virtual-prefix"
    make_dataset(actual / "data", ["own-task"])
    make_dataset(virtual / "data", ["unrelated-task"])
    (actual / "install.json").write_text(json.dumps({
        "install_root": str(virtual), "data_root": str(virtual / "data"),
    }), encoding="utf-8")
    baseline = backup_upgrade_data(capture_upgrade_data(actual))
    assert baseline["before"]["task_ids"] == ["own-task"]
    assert dataset_snapshot(Path(baseline["backup_root"]))["task_ids"] == ["own-task"]
    assert dataset_snapshot(virtual / "data")["task_ids"] == ["unrelated-task"]
    assert verify_upgrade_data(baseline, actual)["preserved"] is True


def test_pinned_physical_install_cannot_silently_change(tmp_path):
    actual = tmp_path / "actual-install"
    make_dataset(actual / "data", ["task"])
    (actual / "install.json").write_text(json.dumps({
        "install_root": str(actual), "data_root": str(actual / "data"),
        "physical_install_root": str(tmp_path / "different-location"),
    }), encoding="utf-8")
    with pytest.raises(DataRecoveryError) as error:
        capture_upgrade_data(actual)
    assert error.value.code == "install_location_changed"
    assert not (actual / "backups").exists()


def test_upgrade_backup_includes_database_and_both_asset_families(tmp_path: Path) -> None:
    install = tmp_path / "installed"
    make_dataset(install / "data", ["old"])
    before = backup_upgrade_data(capture_upgrade_data(install))
    copied = dataset_snapshot(Path(before["backup_root"]))
    assert copied["task_ids"] == before["before"]["task_ids"]
    assert copied["assets"] == before["before"]["assets"]
    assert verify_upgrade_data(before, install)["backup_root"] == before["backup_root"]


def test_first_install_does_not_create_an_empty_backup(tmp_path: Path) -> None:
    install = tmp_path / "installed"
    assert "backup_root" not in backup_upgrade_data(capture_upgrade_data(install))
    assert not (install / "backups").exists()


@pytest.mark.parametrize("same_history", [True, False])
def test_backup_label_is_bound_to_the_previous_installation_and_data(tmp_path, monkeypatch, same_history):
    monkeypatch.delenv("VISUAL_DIRECTOR_INSTALL_ROOT", raising=False)
    install = tmp_path / "program"
    install.mkdir()
    source = tmp_path / "shared" / "data"
    make_dataset(source, ["private-article"])
    manifest = install / "install.json"
    manifest.write_text(json.dumps({
        "data_root": str(source if same_history else install / "data"),
        "current_version": "1.2.1", "private": "do-not-copy",
    }), encoding="utf-8-sig")
    saved = backup_upgrade_data(capture_upgrade_data(install, target_data_root=source))
    note = Path(saved["backup_root"]) / "backup-info.json"
    metadata = json.loads(note.read_text(encoding="utf-8"))
    assert set(metadata) == {"created_at", "source_version"}
    manifest.write_text('{"current_version":"9.9.9"}', encoding="utf-8")
    identity = runtime_identity(database_path=source / "visual-director.db")
    item, = list_backups(identity)["items"]
    assert item["time_kind"] == "created"
    assert item["source_version"] == ("1.2.1" if same_history else None)
    note.write_text("broken", encoding="utf-8")
    item, = list_backups(identity)["items"]
    assert item["time_kind"] == "modified" and item["source_version"] is None


def test_unhealthy_or_missing_original_database_blocks(tmp_path: Path) -> None:
    install = tmp_path / "installed"
    make_dataset(install / "data", ["task"])
    before = capture_upgrade_data(install)
    (install / "data/visual-director.db").write_bytes(b"not a database")
    with pytest.raises(DataRecoveryError) as error:
        verify_upgrade_data(before, install)
    assert error.value.code == "upgrade_dataset_unhealthy"
    (install / "data/visual-director.db").unlink()
    with pytest.raises(DataRecoveryError):
        verify_upgrade_data(before, install)


def test_snapshot_cannot_be_used_for_another_install(tmp_path: Path) -> None:
    before = capture_upgrade_data(tmp_path / "first")
    with pytest.raises(DataRecoveryError) as error:
        verify_upgrade_data(before, tmp_path / "other")
    assert error.value.code == "upgrade_snapshot_invalid"


def test_helper_uses_only_stdlib_and_emits_structured_failure(tmp_path: Path) -> None:
    source = tmp_path / "old-data"
    make_dataset(source, ["old"])
    install = tmp_path / "installed"
    install.mkdir()
    (install / "install.json").write_text(json.dumps({"data_root": str(source)}), encoding="utf-8")
    result = subprocess.run([sys.executable, "-S", str(REPO / "scripts/check-upgrade-data.py"),
                             "capture", "--install-root", str(install),
                             "--snapshot", str(tmp_path / "snapshot.json"), "--candidate", str(source),
                             "--api-base", "http://127.0.0.1:1/api/v1"],
                            cwd=tmp_path, capture_output=True, text=True, encoding="utf-8", timeout=10)
    assert result.returncode == 2
    assert json.loads(result.stdout)["error"]["code"] == "upgrade_data_root_changed"
    assert not (tmp_path / "snapshot.json").exists()


@pytest.mark.parametrize("record", ["install", "legacy-runtime", "shared-profile"])
def test_upgrade_checks_registered_workbench_before_changing_port(tmp_path, record):
    install = tmp_path / "installed"
    install.mkdir()
    target = (tmp_path / "shared" if record == "shared-profile" else install) / "data"
    hits = []

    class Health(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"application": "wechat_visual_director_workbench",
                                        "runtime_identity": {"data_root": str(target)}}).encode())

    with HTTPServer(("127.0.0.1", 0), Health) as server:
        origin = f"http://127.0.0.1:{server.server_port}"
        address = {"api_base": origin + "/api/v1", "web_base": origin}
        snapshot = tmp_path / "snapshot.json"
        args = [sys.executable, "-S", str(REPO / "scripts/check-upgrade-data.py"),
                "capture", "--install-root", str(install), "--snapshot", str(snapshot)]
        manifest = {"data_root": str(target)}
        if record == "install":
            manifest.update(address)
        elif record == "legacy-runtime":
            (install / "runtime").mkdir()
            (install / "runtime/runtime.json").write_text(json.dumps(address), encoding="utf-8")
        else:
            manifest.update(api_base="http://127.0.0.1:2/api/v1", web_base="http://127.0.0.1:2")
            args += ["--target-data-root", str(target), "--profile-api-base", address["api_base"],
                     "--profile-web-base", address["web_base"]]
        (install / "install.json").write_text(json.dumps(manifest), encoding="utf-8-sig")
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            switched = subprocess.run([*args, "--web-base", "http://127.0.0.1:1"], cwd=tmp_path,
                                      capture_output=True, timeout=10)
            assert switched.returncode == 2
            assert json.loads(switched.stdout)["error"]["code"] == "upgrade_address_in_use"
            assert not snapshot.exists()
            same = subprocess.run(args, cwd=tmp_path, capture_output=True, timeout=10)
            assert same.returncode == 0, same.stdout
            captured = json.loads(same.stdout)["data_continuity"]
            assert {key: captured[key] for key in address} == address
            assert hits == ["/health", "/health"]
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize("explicit_candidate", [False, True])
def test_helper_in_developer_working_directory_can_start_independently(tmp_path, explicit_candidate):
    source = tmp_path / "developer/apps/api/data"
    make_dataset(source, ["developer-task"])
    original = dataset_snapshot(source)
    install = tmp_path / "installed"
    snapshot = tmp_path / "snapshot.json"
    args = [sys.executable, "-S", str(REPO / "scripts/check-upgrade-data.py"), "capture",
            "--install-root", str(install), "--snapshot", str(snapshot), "--api-base", "http://127.0.0.1:1/api/v1"]
    if explicit_candidate:
        args.extend(["--candidate", str(source)])
    result = subprocess.run(args, cwd=source.parents[2], capture_output=True, text=True, encoding="utf-8", timeout=10)
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is True and payload["data_continuity"]["captured"] is True
    assert len(payload["data_continuity"]["migration_candidates"]) == int(explicit_candidate)
    assert json.loads(snapshot.read_text(encoding="utf-8"))["before"]["task_count"] == 0
    assert dataset_snapshot(source) == original
    assert not (install / "data").exists()


def _bootstrap_fixture(tmp_path):
    source = tmp_path / "package"
    scripts = source / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(REPO / "scripts/bootstrap.ps1", scripts)
    copy_install_checks(source)
    helper = source / "skills/wechat-visual-director/scripts/windows-install-paths.ps1"
    helper.parent.mkdir(parents=True)
    shutil.copy2(REPO / "skills/wechat-visual-director/scripts/windows-install-paths.ps1", helper)
    return source, scripts


@pytest.mark.skipif(os.name != "nt", reason="Windows bootstrap behavior")
def test_bootstrap_blocks_recorded_root_change_before_stop_or_install(tmp_path: Path) -> None:
    source, scripts = _bootstrap_fixture(tmp_path)
    (scripts / "install.ps1").write_text("throw 'Installer must not run'", encoding="utf-8")
    make_dataset(source / "apps/api/data", ["old"])
    install = tmp_path / "installed"
    install.mkdir()
    (install / "install.json").write_text(json.dumps({"data_root": str(source / "apps/api/data")}), encoding="utf-8")
    env = {**os.environ, "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"]}
    result = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                             str(scripts / "bootstrap.ps1"), "-Isolated", "-InstallRoot", str(tmp_path / "installed"),
                             "-ApiBase", "http://127.0.0.1:1/api/v1"],
                            cwd=tmp_path, env=env, capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert result.returncode == 2
    assert json.loads(result.stdout)["error"]["code"] == "upgrade_data_root_changed"
    assert "Stopping the currently installed" not in result.stderr
    assert "Installing the repository" not in result.stderr
    assert not (install / "runtime").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows bootstrap behavior")
def test_bootstrap_reaches_installer_without_importing_independent_source(tmp_path):
    source, scripts = _bootstrap_fixture(tmp_path)
    (scripts / "install.ps1").write_text("Write-Output '{\"ok\":false,\"error\":{\"code\":\"test_boundary\"}}'; exit 2", encoding="utf-8")
    data = source / "apps/api/data"
    make_dataset(data, ["developer-task"])
    original = dataset_snapshot(data)
    env = {**os.environ, "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"]}
    result = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                             str(scripts / "bootstrap.ps1"), "-Isolated", "-InstallRoot", str(tmp_path / "installed"),
                             "-ApiBase", "http://127.0.0.1:1/api/v1"],
                            cwd=source, env=env, capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert json.loads(result.stdout)["error"]["code"] == "install_failed"
    assert "Installing the repository" in result.stderr
    assert "Stopping the currently installed" not in result.stderr
    assert dataset_snapshot(data) == original
    assert not (tmp_path / "installed/data").exists()
