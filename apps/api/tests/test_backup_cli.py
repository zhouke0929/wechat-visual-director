"""The offline Agent can inspect backups before the workbench opens."""

import json
import os
from pathlib import Path

import pytest

from test_data_recovery import make_dataset
from visual_director import backup_catalog, cli
from visual_director.data_recovery import DATASET_DATABASE


UPGRADE = "data-before-upgrade-00000000000040008000000000000001"
RECOVERY = "data-before-recovery-20261213T031522000123Z"


@pytest.fixture(autouse=True)
def offline(tmp_path, monkeypatch):
    for key in tuple(os.environ):
        if key.startswith("VISUAL_DIRECTOR_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VISUAL_DIRECTOR_HOME", str(tmp_path / "runtime"))
    monkeypatch.setenv("VISUAL_DIRECTOR_PROJECT_ROOT", str(tmp_path / "project"))
    for entry in ("_ensure_services", "_probe_json", "_request_json", "recover_dataset", "_runtime_home"):
        monkeypatch.setattr(cli, entry, lambda *a, **kw: pytest.fail("expected offline read only"))


def run(capsys, *args, error=None):
    code = cli.run(["data", "backups", *args, "--json"])
    captured = capsys.readouterr()
    assert not captured.err
    result = json.loads(captured.out)
    if error:
        assert code != 0 and result["ok"] is False and result["error"]["code"] == error
    else:
        assert code == 0 and result["ok"] is True
    assert "private-" not in captured.out and "原来正文" not in captured.out
    if not args or error:
        assert Path.cwd().name not in captured.out
        assert '"path"' not in captured.out
    return result


def snapshot(root):
    return {
        item.relative_to(root): (item.stat().st_mtime_ns, item.read_bytes()) if item.is_file() else None
        for item in root.rglob("*")
    }


@pytest.mark.parametrize("mode", ["source", "data_root", "database", "persistent"])
def test_offline_backups_without_current_database(tmp_path, monkeypatch, capsys, mode):
    owner = tmp_path / ("project/apps/api" if mode == "source" else "共享目录 #1")
    backup = owner / "backups" / UPGRADE
    make_dataset(backup, ["private-a", "private-b"])
    if mode in {"data_root", "persistent"}:
        monkeypatch.setenv("VISUAL_DIRECTOR_DATA_ROOT", str(owner / "data"))
    if mode in {"database", "persistent"}:
        monkeypatch.setenv("VISUAL_DIRECTOR_DB", str(owner / "data" / "custom.db"))
    if mode == "persistent":
        install = tmp_path / "旧安装"
        monkeypatch.setenv("VISUAL_DIRECTOR_INSTALL_ROOT", str(install))
        make_dataset(install / "backups" / RECOVERY, ["private-old"])
    before = snapshot(tmp_path)
    result = run(capsys)
    by_id = {item["id"]: item for item in result["items"]}
    assert result["verified_count"] == len(by_id) == (2 if mode == "persistent" else 1)
    assert by_id["data--" + UPGRADE]["task_count"] == 2
    if mode == "persistent":
        assert by_id["install--" + RECOVERY]["task_count"] == 1
    assert result["duplicate_count"] == result["reclaimable_bytes"] == 0
    assert snapshot(tmp_path) == before


def test_in_memory_database_never_scans_disk(tmp_path, monkeypatch, capsys):
    make_dataset(tmp_path / "backups" / UPGRADE, ["private-a"])
    monkeypatch.setenv("VISUAL_DIRECTOR_INSTALL_ROOT", str(tmp_path))
    monkeypatch.setenv("VISUAL_DIRECTOR_DB", ":memory:")
    assert run(capsys)["items"] == []
    run(capsys, "--locate", "install--" + UPGRADE, error="backup_unavailable")


def test_conflicting_roots_never_choose_one_history(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("VISUAL_DIRECTOR_DATA_ROOT", str(tmp_path / "a/data"))
    monkeypatch.setenv("VISUAL_DIRECTOR_DB", str(tmp_path / "b/data" / DATASET_DATABASE))
    for args in [(), ("--locate", "data--" + UPGRADE)]:
        run(capsys, *args, error="backup_data_root_conflict")
    assert not list(tmp_path.iterdir())


def test_only_locate_returns_a_path_and_rechecks_the_copy(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("VISUAL_DIRECTOR_DATA_ROOT", str(tmp_path / "data"))
    backup = tmp_path / "backups" / UPGRADE
    make_dataset(backup, ["private-a"])
    item, = run(capsys)["items"]
    monkeypatch.setattr(backup_catalog, "preview_backups", lambda *a: pytest.fail("do not rescan all backups"))
    before = snapshot(tmp_path)
    location = run(capsys, "--locate", item["id"])
    assert location["id"] == item["id"] and Path(location["path"]) == backup
    assert snapshot(tmp_path) == before
    run(capsys, "--locate", str(backup), error="backup_unavailable")
    (backup / DATASET_DATABASE).write_bytes(b"broken")
    run(capsys, "--locate", item["id"], error="backup_unavailable")
