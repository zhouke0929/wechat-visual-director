"""Real Windows handle/path checks in isolated folders; no user installs/network."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
HELPER = REPO / "skills/wechat-visual-director/scripts/windows-install-paths.ps1"
pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows physical path/installer contracts")


def run_ps(tmp_path, body, *, local=None):
    script = tmp_path / "check.ps1"
    script.write_text(
        "$ErrorActionPreference='Stop'\n[Console]::OutputEncoding=New-Object Text.UTF8Encoding($false)\n"
        + f". '{str(HELPER).replace(chr(39), chr(39)*2)}'\n" + body,
        encoding="utf-8-sig",
    )
    env = {**os.environ, "LOCALAPPDATA": str(local or tmp_path / "local")}
    result = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                            capture_output=True, text=True, encoding="utf-8", timeout=30, env=env)
    assert result.stdout.strip(), result.stderr
    return result, json.loads(result.stdout)


def lit(path):
    return "'" + str(path).replace("'", "''") + "'"


def mark(root):
    root.mkdir(parents=True)
    (root / "install.json").write_text('{"current_version":"test"}', encoding="utf-8")


@pytest.mark.parametrize("kind", ["normal", "cache", "retained"])
def test_only_existing_install_is_reused_across_host_paths(tmp_path, kind):
    local = tmp_path / "local"
    normal = local / "wechat-visual-director"
    cache = local / "Packages/OpenAI.Codex_test/LocalCache/Local/wechat-visual-director"
    selected = normal if kind == "normal" else cache
    if kind == "retained":
        (selected / "data").mkdir(parents=True)
        (selected / "data/visual-director.db").write_bytes(b"retained; do not open or alter")
    else:
        mark(selected)
    process, result = run_ps(tmp_path, "Resolve-WvdInstallLocation | ConvertTo-Json -Depth 5", local=local)
    assert process.returncode == 0, process.stderr
    assert Path(result["actual_root"]) == selected.resolve()
    assert result["existing_install"] is True
    if kind != "normal":
        assert not normal.exists()


def test_two_distinct_installs_block_without_selecting_newest_or_modifying(tmp_path):
    local = tmp_path / "local"
    roots = [local / "wechat-visual-director",
             local / "Packages/OpenAI.Codex_test/LocalCache/Local/wechat-visual-director"]
    for root in roots:
        mark(root)
    before = [(root / "install.json").read_bytes() for root in roots]
    process, result = run_ps(tmp_path, "try { Resolve-WvdInstallLocation } catch { Get-WvdPathFailure $_.Exception | ConvertTo-Json -Depth 5; exit 2 }", local=local)
    assert process.returncode == 2
    assert result["code"] == "install_location_ambiguous"
    assert set(result["details"]["candidates"]) == {str(p.resolve()) for p in roots}
    assert [(root / "install.json").read_bytes() for root in roots] == before


def test_explicit_selection_does_not_scan_or_modify_other_installs(tmp_path):
    local = tmp_path / "local"
    chosen = tmp_path / "chosen"
    mark(chosen)
    mark(local / "wechat-visual-director")
    mark(local / "Packages/OpenAI.Codex_test/LocalCache/Local/wechat-visual-director")
    process, result = run_ps(tmp_path, f"Resolve-WvdInstallLocation {lit(chosen)} | ConvertTo-Json -Depth 5", local=local)
    assert process.returncode == 0, process.stderr
    assert result["actual_root"] == str(chosen.resolve())
    assert result["explicit_selection"] is True


def test_fresh_resolution_does_not_create_an_empty_install(tmp_path):
    (tmp_path / "local").mkdir()
    process, result = run_ps(tmp_path, "Resolve-WvdInstallLocation | ConvertTo-Json -Depth 5")
    assert process.returncode == 0, process.stderr
    assert result["existing_install"] is False
    assert not Path(result["actual_root"]).exists()


def test_selection_checks_physical_pin_before_install_or_upgrade(tmp_path):
    root = tmp_path / "local/wechat-visual-director"
    mark(root)
    (root / "install.json").write_text(json.dumps({"physical_install_root": str(tmp_path / "elsewhere")}), encoding="utf-8")
    process, result = run_ps(tmp_path, "try { Resolve-WvdInstallLocation } catch { Get-WvdPathFailure $_.Exception | ConvertTo-Json -Depth 5; exit 2 }")
    assert process.returncode == 2
    assert result["code"] == "install_location_changed"
    assert not (root / "versions").exists()


def test_directory_aliases_are_one_install_not_a_conflict(tmp_path):
    local = tmp_path / "local"
    normal = local / "wechat-visual-director"
    cache = local / "Packages/OpenAI.Codex_test/LocalCache/Local/wechat-visual-director"
    mark(normal)
    cache.parent.mkdir(parents=True)
    body = (f"New-Item -ItemType Junction -Path {lit(cache)} -Target {lit(normal)} | Out-Null\n"
            "Resolve-WvdInstallLocation | ConvertTo-Json -Depth 5")
    process, result = run_ps(tmp_path, body, local=local)
    assert process.returncode == 0, process.stderr
    assert len(result["candidates"]) == 1
    assert Path(result["actual_root"]).resolve() == normal.resolve()


def launcher_fixture(tmp_path, *, pinned=False):
    actual = tmp_path / "actual"
    recorded = tmp_path / "virtual"
    version = actual / "versions/test"
    scripts = version / "scripts"
    scripts.mkdir(parents=True)
    helper = version / "skills/wechat-visual-director/scripts/windows-install-paths.ps1"
    helper.parent.mkdir(parents=True)
    shutil.copy2(HELPER, helper)
    shutil.copy2(REPO / "scripts/persistent-launcher.ps1", actual / "visual-director.ps1")
    (scripts / "visual-director.ps1").write_text(
        "@{data=$env:VISUAL_DIRECTOR_DATA_ROOT; app=$env:VISUAL_DIRECTOR_PROJECT_ROOT; "
        "config=$env:VISUAL_DIRECTOR_ENV_FILE; runtime=$env:VISUAL_DIRECTOR_HOME} | ConvertTo-Json; exit 0",
        encoding="utf-8",
    )
    manifest = {"install_root": str(recorded), "current_version": "test",
                "current_root": str(recorded / "versions/test"), "data_root": str(recorded / "data"),
                "config_file": str(recorded / "config/.env.local"), "runtime_root": str(recorded / "runtime")}
    if pinned:
        manifest["physical_install_root"] = str(recorded)
    (actual / "install.json").write_text(json.dumps(manifest), encoding="utf-8")
    return actual, recorded


def test_launcher_rebinds_old_virtual_prefix_without_reading_other_data(tmp_path):
    actual, recorded = launcher_fixture(tmp_path)
    (recorded / "data").mkdir(parents=True)
    marker = recorded / "data/do-not-touch.txt"
    marker.write_text("other installation", encoding="utf-8")
    process, result = run_ps(tmp_path, f"& {lit(actual / 'visual-director.ps1')} doctor --json\nexit $LASTEXITCODE")
    assert process.returncode == 0, process.stderr
    assert result == {"data": str(actual / "data"), "app": str(actual / "versions/test"),
                      "config": str(actual / "config/.env.local"), "runtime": str(actual / "runtime")}
    assert marker.read_text() == "other installation"


def test_launcher_refuses_pinned_location_change_before_start(tmp_path):
    actual, _ = launcher_fixture(tmp_path, pinned=True)
    process, result = run_ps(tmp_path, f"& {lit(actual / 'visual-director.ps1')} serve --json\nexit $LASTEXITCODE")
    assert process.returncode == 2
    assert result["error"]["code"] == "install_location_changed"


def registered_launcher(tmp_path):
    actual, _ = launcher_fixture(tmp_path)
    home = tmp_path / "共享历史"
    home.mkdir()
    manifest_path = actual / "install.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest.update(user_data_home=str(home), user_profile_id="local-test")
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    profile = {"schema_version": "user_profile.v1", "profile_id": "local-test",
               "active_install_root": str(actual), "data_root": str(home / "data"),
               "config_file": str(home / "config/.env.local"), "runtime_root": str(home / "runtime")}
    (home / "profile.json").write_text(json.dumps(profile), encoding="utf-8")
    return actual / "visual-director.ps1", home


def test_missing_registered_database_only_allows_offline_backup_queries(tmp_path):
    launcher, home = registered_launcher(tmp_path)
    key = "data--data-before-upgrade-" + "0" * 32
    queries = ["data backups", "data backups --json", f"data backups --locate {key}",
               f"data backups --locate {key} --json", f"data backups --json --locate {key}"]
    blocked = ["serve --json", "doctor --json", "data scan --json", "data recover --from here --activate --yes",
               "data cleanup-backups --preview-token " + "a" * 64 + " --yes --json",
               "data backups --yes", "data backups --json --json", "data backups --locate",
               "data backups --locate --json", "data backups --locate ../other", "data backups delete"]
    # The version launcher is a stub that only emits its environment. Run all
    # argument shapes through the real persistent launcher and profile helper.
    lines = [f"(& {lit(launcher)} {command} | ConvertFrom-Json)" for command in queries + blocked]
    process, results = run_ps(tmp_path, "@(\n" + "\n".join(lines) + "\n) | ConvertTo-Json -Depth 5\nexit 0")
    assert process.returncode == 0, process.stderr
    assert len(results) == len(queries) + len(blocked)
    for result in results[:len(queries)]:
        assert Path(result["data"]) == home / "data"
    for result in results[len(queries):]:
        assert result["error"]["code"] == "install_location_check_failed"
        assert "database is missing" in result["error"]["message"]
    assert list(home.iterdir()) == [home / "profile.json"]


def _with_cli(launcher):
    version_launcher = launcher.parent / "versions/test/scripts/visual-director.ps1"
    # Exercise the real CLI without requiring a second packaged Python runtime.
    version_launcher.write_text(
        f"$env:PYTHONPATH = {lit(REPO / 'apps/api/src')}\n"
        f"& {lit(sys.executable)} -B -m visual_director.cli @args\nexit $LASTEXITCODE\n",
        encoding="utf-8-sig",
    )


def test_launcher_lists_and_locates_a_backup_without_starting_or_rebuilding_history(tmp_path):
    from test_data_recovery import make_dataset

    launcher, home = registered_launcher(tmp_path)
    _with_cli(launcher)
    backup = home / "backups" / ("data-before-upgrade-" + "a" * 32)
    make_dataset(backup, ["private-article"])
    process, preview = run_ps(tmp_path, f"& {lit(launcher)} data backups --json\nexit $LASTEXITCODE")
    assert process.returncode == 0, process.stderr
    assert preview["verified_count"] == 1 and "private-article" not in process.stdout
    entry, = preview["items"]
    assert "path" not in entry and entry["task_count"] == 1
    process, location = run_ps(tmp_path, f"& {lit(launcher)} data backups --locate {entry['id']} --json\nexit $LASTEXITCODE")
    assert process.returncode == 0, process.stderr
    assert Path(location["path"]) == backup
    assert not (home / "data").exists() and not (home / "runtime").exists()


def test_launcher_cleans_only_confirmed_duplicates_in_registered_history(tmp_path):
    from test_data_recovery import make_dataset

    launcher, home = registered_launcher(tmp_path)
    _with_cli(launcher)
    make_dataset(home / "data", ["private-live"])
    copies = [home / "backups" / ("data-before-upgrade-" + key * 32) for key in ("a", "b")]
    make_dataset(copies[0], ["private-backup"])
    shutil.copytree(*copies)
    process, report = run_ps(tmp_path, f"& {lit(launcher)} data backups --json\nexit $LASTEXITCODE")
    assert process.returncode == 0 and report["duplicate_count"] == 1
    assert "private-" not in process.stdout
    command = f"& {lit(launcher)} data cleanup-backups --preview-token {report['cleanup_token']} --yes --json"
    process, receipt = run_ps(tmp_path, command + "\nexit $LASTEXITCODE")
    assert process.returncode == 0 and receipt["removed_count"] == 1
    assert sum(p.exists() for p in copies) == 1 and (home / "data/visual-director.db").is_file()
    assert not (home / "runtime").exists() and "private-" not in process.stdout


@pytest.mark.parametrize("damage", ["profile_id", "data_root", "db_is_directory"])
def test_backup_inspection_does_not_relax_registration_checks(tmp_path, damage):
    launcher, home = registered_launcher(tmp_path)
    profile_path = home / "profile.json"
    if damage == "db_is_directory":
        (home / "data/visual-director.db").mkdir(parents=True)
    else:
        profile = json.loads(profile_path.read_text(encoding="utf-8"))
        profile[damage] = str(tmp_path / "unrelated")
        profile_path.write_text(json.dumps(profile), encoding="utf-8")
    process, result = run_ps(tmp_path, f"& {lit(launcher)} data backups --json\nexit $LASTEXITCODE")
    assert process.returncode == 2
    assert result["error"]["code"] == "install_location_check_failed"
    assert not (tmp_path / "unrelated").exists()


def test_legacy_helper_retains_existing_missing_database_guard(tmp_path):
    launcher, home = registered_launcher(tmp_path)
    helper = launcher.parent / "versions/test/skills/wechat-visual-director/scripts/windows-install-paths.ps1"
    # Simulate the original one-parameter helper paired with an updated launcher.
    with helper.open("a", encoding="utf-8") as stream:
        stream.write("\nfunction Read-WvdUserProfile([string]$HomeDirectory) {\n"
                     "  if ($args.Count) { throw 'Unsupported argument' }\n"
                     "  if (-not (Test-Path (Join-Path $HomeDirectory 'data/visual-director.db'))) { throw 'Missing legacy database' }\n"
                     "  Get-Content -LiteralPath (Join-Path $HomeDirectory 'profile.json') -Raw | ConvertFrom-Json\n}\n")
    process, result = run_ps(tmp_path, f"& {lit(launcher)} data backups --json\nexit $LASTEXITCODE")
    assert process.returncode == 2 and result["error"]["message"] == "Missing legacy database"
    (home / "data").mkdir()
    (home / "data/visual-director.db").touch()
    process, result = run_ps(tmp_path, f"& {lit(launcher)} doctor --json\nexit $LASTEXITCODE")
    assert process.returncode == 0 and Path(result["data"]) == home / "data"


def test_old_launcher_needs_upgrade_if_its_recorded_root_points_elsewhere(tmp_path):
    actual, recorded = launcher_fixture(tmp_path)
    (actual / "versions/test/skills/wechat-visual-director/scripts/windows-install-paths.ps1").unlink()
    recorded.mkdir()
    process, result = run_ps(tmp_path, f"try {{ Assert-WvdLegacyLauncher {lit(actual)}; throw 'must not start' }} catch {{ Get-WvdPathFailure $_.Exception | ConvertTo-Json -Depth 5; exit 2 }}")
    assert process.returncode == 2
    assert result["code"] == "install_location_upgrade_required"


def test_upgrade_repairs_metadata_before_using_old_launcher_without_moving_data(tmp_path):
    actual, recorded = launcher_fixture(tmp_path)
    (actual / "data").mkdir()
    marker = actual / "data/task.bin"
    marker.write_bytes(b"owned data")
    process, result = run_ps(tmp_path, f"Update-WvdLegacyManifestPaths {lit(actual)}\nGet-Content -LiteralPath {lit(actual / 'install.json')} -Raw")
    assert process.returncode == 0, process.stderr
    assert result["install_root"] == result["physical_install_root"] == str(actual)
    assert result["current_root"] == str(actual / "versions/test")
    assert result["data_root"] == str(actual / "data")
    assert marker.read_bytes() == b"owned data"
    assert not recorded.exists()
