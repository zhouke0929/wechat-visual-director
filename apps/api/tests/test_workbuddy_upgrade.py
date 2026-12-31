"""An optional host copy must never be confused with an installer-owned directory."""
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys

import pytest
from installer_fixture import copy_install_checks

ROOT = Path(__file__).resolve().parents[3]
HELPER = ROOT / "scripts/sync-workbuddy-skill.py"
NAME = "wechat-visual-director"


def seed(root, marker):
    root.mkdir(parents=True)
    (root / "SKILL.md").write_text(marker, encoding="utf-8")
    (root / "reference.md").write_text(marker, encoding="utf-8")


@pytest.fixture
def versions(tmp_path):
    home, install = tmp_path / "user home", tmp_path / "program"
    old, new = [install / "versions" / v / "skills" / NAME for v in ("1.1", "1.2")]
    seed(old, "old")
    seed(new, "new")
    (install / "install.json").write_text('{"current_version":"1.1"}')
    target = home / ".workbuddy" / "skills" / NAME
    call = lambda: subprocess.check_output(
        [sys.executable, HELPER, home, install, "1.2"], text=True).strip()
    return target, old, new, call


def test_optional_existing_only_and_repeat(versions):
    target, old, new, call = versions
    assert call() == "absent" and not target.parents[1].exists()
    shutil.copytree(old, target)
    assert call() == "updated"
    assert (target / "reference.md").read_bytes() == (new / "reference.md").read_bytes()
    assert call() == "current"


@pytest.mark.parametrize("difference", ["edited", "extra", "missing", "unknown", "emptydir"])
def test_unknown_or_custom_kept(versions, difference):
    target, old, _, call = versions
    shutil.copytree(old, target)
    if difference == "edited":
        (target / "reference.md").write_text("my changes")
    elif difference == "extra":
        (target / ".notes").write_text("mine")
    elif difference == "missing":
        (target / "reference.md").unlink()
    elif difference == "emptydir":
        (target / "my folder").mkdir()
    else:
        (old.parents[3] / "install.json").unlink()
    tree = runpy.run_path(str(HELPER))["tree"]
    before = tree(target)
    assert call() == "preserved" and tree(target) == before


def test_redirected_host_is_not_written(versions, tmp_path):
    target, old, _, call = versions
    elsewhere = tmp_path / "external"
    shutil.copytree(old, elsewhere / "skills" / NAME)
    target.parents[2].mkdir()
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(target.parents[1]), str(elsewhere)],check=True)
    else:
        target.parents[1].symlink_to(elsewhere, target_is_directory=True)
    assert call() == "preserved"
    assert (elsewhere / "skills" / NAME / "SKILL.md").read_text() == "old"


@pytest.fixture
def package(tmp_path):
    source, install, home = [tmp_path / d for d in ("source", "program", "host home")]
    scripts = source / "scripts"
    scripts.mkdir(parents=True)
    copy_install_checks(source)
    for name in ("install", "persistent-launcher", "uninstall", "visual-director"):
        for ext in (".ps1", ".sh", ".cmd"):
            path = ROOT / "scripts" / (name + ext)
            if path.exists():
                shutil.copy2(path, scripts)
    shutil.copy2(HELPER, scripts)
    src = source / "skills" / NAME
    shutil.copytree(ROOT / "skills" / NAME, src)
    dist = source / "apps/web/dist"
    dist.mkdir(parents=True)
    (dist / "index.html").write_text("ok")
    (source / ".env.example").touch()
    def install_as(v, *, success=True):
        (source / "VERSION").write_text(v)
        cmd = ["powershell","-NoProfile","-ExecutionPolicy","Bypass","-File",scripts/"install.ps1",
               "-Isolated","-InstallRoot",install,"-HostHome",home,"-SkipDependencies"] if os.name=="nt" else [
               "bash",scripts/"install.sh","--install-root",install,"--host-home",home,"--skip-dependencies"]
        r=subprocess.run(cmd, capture_output=True, timeout=120,
                         env={**os.environ, "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"]})
        assert (r.returncode == 0) == success, (r.stdout,r.stderr)
        return json.loads(r.stdout.decode("utf-8-sig"))
    return src, install, home, install_as


def test_real_installer_refreshes_private_copy_and_reports_preserved(package):
    src, install, home, install_as = package
    target=home/".workbuddy/skills"/NAME
    assert install_as("1.1")["host_registration"]["workbuddy_status"]=="absent"
    assert not target.parents[1].exists()
    shutil.copytree(home/".agents/skills"/NAME,target)
    (src/"SKILL.md").write_text("next version")
    assert install_as("1.2")["host_registration"]["workbuddy_status"]=="updated"
    assert (target/"SKILL.md").read_text()=="next version"
    (target/"local.md").write_text("keep")
    (src/"SKILL.md").write_text("third version")
    assert "workbuddy_skill_preserved" in install_as("1.3")["warnings"]
    assert (target/"local.md").read_text()=="keep"
    assert (target/"SKILL.md").read_text()=="next version"
    assert (home/".codex/skills"/NAME/"SKILL.md").read_text()=="third version"


ROOTS = {"codex": ".codex/skills", "agents": ".agents/skills", "opencode": ".config/opencode/skills"}


def test_registration_backs_up_local_files_but_not_previous_official_code(package):
    src, install, home, install_as = package
    (src / "obsolete.py").write_bytes(b"old official")
    install_as("1.0")
    for host, relative in ROOTS.items():
        dest = home / relative / NAME
        (dest / "SKILL.md").write_bytes(f"custom {host}".encode())
        (dest / "scripts/.private").write_bytes(f"private {host}".encode())
    private = home / ".workbuddy/skills" / NAME
    shutil.copytree(home / ROOTS["agents"] / NAME, private)
    command = home / ".config/opencode/commands" / (NAME + ".md")
    command.write_bytes(b"my command")
    (src / "obsolete.py").unlink()
    (src / "SKILL.md").write_bytes(b"new official")
    result = install_as("1.1")
    backup = Path(result["host_registration"]["backup_root"])
    assert backup.is_relative_to(install / "backups")
    assert "host_skill_local_changes_backed_up" in result["warnings"]
    assert "workbuddy_skill_preserved" in result["warnings"]
    assert (private / "SKILL.md").read_bytes() == b"custom agents"
    assert (private / "scripts/.private").read_bytes() == b"private agents"
    for host, relative in ROOTS.items():
        dest = home / relative / NAME
        assert (dest / "SKILL.md").read_bytes() == b"new official"
        assert not (dest / "obsolete.py").exists()
        assert not (dest / "scripts/.private").exists()
        assert not (dest / "apps").exists()
        assert (backup / host / "SKILL.md").read_bytes() == f"custom {host}".encode()
        assert (backup / host / "scripts/.private").read_bytes() == f"private {host}".encode()
        assert not (backup / host / "obsolete.py").exists()
    assert (backup / "opencode-command.md").read_bytes() == b"my command"
    assert b"my command" not in command.read_bytes()
    assert not install_as("1.1")["host_registration"].get("backup_root")
    assert (backup / "codex/SKILL.md").read_bytes() == b"custom codex"


def test_failed_backup_keeps_all_registrations_recoverable_then_retry(package):
    src, install, home, install_as = package
    install_as("1.0")
    target = home / ROOTS["opencode"] / NAME / "SKILL.md"
    target.write_bytes(b"keep on failure")
    blocker = install / "backups/host-skills"
    blocker.parent.mkdir(exist_ok=True)
    blocker.write_bytes(b"not a directory")
    (src / "SKILL.md").write_bytes(b"updated skill")
    before = {host: (home / path / NAME / "SKILL.md").read_bytes() for host, path in ROOTS.items()}
    result = install_as("1.1", success=False)
    assert result["error"]["code"] == "host_skill_registration_failed"
    assert before == {host: (home / path / NAME / "SKILL.md").read_bytes() for host, path in ROOTS.items()}
    assert json.loads((install / "install.json").read_text(encoding="utf-8-sig"))["current_version"] == "1.0"
    blocker.unlink()
    recovered = install_as("1.1")
    backup = Path(recovered["host_registration"]["backup_root"])
    assert (backup / "opencode/SKILL.md").read_bytes() == b"keep on failure"
    assert target.read_bytes() == b"updated skill"


def test_clean_official_upgrade_and_bom_history(package):
    src, install, home, install_as = package
    history = install / "config/install-history.json"
    history.parent.mkdir(parents=True)
    history.write_text(json.dumps({"last_version":"0.9","data_root":str(install / "data")}), encoding="utf-8-sig")
    (src / "removed.py").write_bytes(b"old official")
    assert install_as("1.0")["previous_version"] == "0.9"
    (src / "removed.py").unlink()
    (src / "SKILL.md").write_bytes(b"new skill")
    result = install_as("1.1")
    assert not result["host_registration"].get("backup_root")
    assert not result["warnings"]
    for relative in ROOTS.values():
        target = home / relative / NAME
        assert (target / "SKILL.md").read_bytes() == b"new skill"
        assert not (target / "removed.py").exists()


def test_registration_rolls_back_partial_swap_and_retries(versions, monkeypatch):
    target, old, new, _ = versions
    home, install = target.parents[2], old.parents[3]
    register = runpy.run_path(str(HELPER))["register"]
    for path in ROOTS.values():
        shutil.copytree(old, home / path / NAME)
    codex_note = home / ROOTS["codex"] / NAME / "note"
    codex_note.write_bytes(b"local")
    original = Path.rename

    def fail_second_swap(path, dest):
        if path.name == "new" and dest == home / ROOTS["agents"] / NAME:
            raise PermissionError("simulate in-use directory")
        return original(path, dest)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", fail_second_swap)
        with pytest.raises(PermissionError):
            register(home, install, "1.2")
    for path in ROOTS.values():
        assert (home / path / NAME / "SKILL.md").read_bytes() == b"old"
    assert codex_note.read_bytes() == b"local"
    assert not list(home.rglob(".wvd-sync-*"))
    result = register(home, install, "1.2")
    assert (Path(result["backup_root"]) / "codex/note").read_bytes() == b"local"
    assert not codex_note.exists()
    for path in ROOTS.values():
        assert (home / path / NAME / "SKILL.md").read_bytes() == b"new"


def test_registration_refuses_redirected_parent(versions, tmp_path):
    target, old, _, _ = versions
    home, install = target.parents[2], old.parents[3]
    register = runpy.run_path(str(HELPER))["register"]
    external = tmp_path / "external"
    shutil.copytree(old, external / "skills" / NAME)
    home.mkdir()
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(home / ".agents"), str(external)], check=True)
    else:
        (home / ".agents").symlink_to(external, target_is_directory=True)
    with pytest.raises(ValueError, match="redirected"):
        register(home, install, "1.2")
    assert (external / "skills" / NAME / "SKILL.md").read_bytes() == b"old"


def test_blocked_rollback_reports_original_and_restores_other_hosts(versions, monkeypatch):
    target, old, _, _ = versions
    home, install = target.parents[2], old.parents[3]
    register = runpy.run_path(str(HELPER))["register"]
    for path in ROOTS.values():
        shutil.copytree(old, home / path / NAME)
    original = Path.rename

    def blocked(path, dest):
        if dest == home / ROOTS["agents"] / NAME:
            raise PermissionError("locked")
        return original(path, dest)

    monkeypatch.setattr(Path, "rename", blocked)
    with pytest.raises(ValueError, match="Rollback blocked") as failure:
        register(home, install, "1.2")
    stage, = (home / ROOTS["agents"]).glob(".wvd-sync-*")
    assert str(stage) in str(failure.value)
    assert (stage / "original/SKILL.md").read_bytes() == b"old"
    assert (home / ROOTS["codex"] / NAME / "SKILL.md").read_bytes() == b"old"


@pytest.mark.parametrize("invalid", ["{", "{}", '{"last_version":"../other"}'])
def test_invalid_install_history_not_silently_overwritten(package, invalid):
    _, install, home, install_as = package
    history = install / "config/install-history.json"
    history.parent.mkdir(parents=True)
    history.write_text(invalid, encoding="utf-8-sig")
    result = install_as("1.0", success=False)
    assert result["error"]["code"] == "install_history_invalid"
    assert history.read_text(encoding="utf-8-sig") == invalid
    assert not (home / ROOTS["agents"]).exists()
